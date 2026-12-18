"""Read the rollback registry and reconcile its representable rows on Agora."""
import os
from uuid import UUID

import psycopg
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DataError, IntegrityError, connections, transaction

from apps.locations import services as locations
from apps.tenancy import services as tenancy

from ...models import Device, DeviceType, Gateway, Sensor, Twin


def source_registry(dsn):
    try:
        with psycopg.connect(dsn) as source:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            # The rollback snapshot identifies the operator by company. Agora
            # supplies its corporate node independently of Canopy's cached link.
            operators = source.execute("SELECT id FROM clients WHERE is_operator <> 0").fetchall()
            # Zero operator companies means the legacy registry was never filled.
            # That snapshot is finished work. Two or more stay ambiguous.
            if not operators:
                return None
            if len(operators) != 1:
                raise CommandError("Expected exactly one operator company in the rollback database.")
            operator_id, = operators[0]
            sites = dict(source.execute("""
                SELECT id, agora_node_id FROM locations WHERE client_id = %s
            """, (operator_id,)).fetchall())
            gateways = source.execute("""
                SELECT g.device_id, g.location_id, d.identifier
                FROM registry_gateway g JOIN registry_device d ON d.id = g.device_id
                WHERE g.location_id = ANY(%s) ORDER BY d.identifier
            """, (list(sites),)).fetchall()
            twins = source.execute("""
                SELECT id, location_id, code, name FROM registry_twin WHERE location_id = ANY(%s)
                ORDER BY location_id, code
            """, (list(sites),)).fetchall()
            gateway_ids = [row[0] for row in gateways]
            twin_ids = [row[0] for row in twins]
            sensors = source.execute("""
                SELECT device_id, gateway_id, twin_id FROM registry_sensor
                WHERE device_id = ANY(%s) OR gateway_id = ANY(%s) OR twin_id = ANY(%s)
                ORDER BY device_id
            """, (gateway_ids, gateway_ids, twin_ids)).fetchall()
            types = dict(source.execute("SELECT slug, name FROM registry_device_type ORDER BY slug").fetchall())
            devices = source.execute("""
                SELECT d.id, d.identifier, t.slug
                FROM registry_device d JOIN registry_device_type t ON t.id = d.device_type_id
                WHERE d.id = ANY(%s) ORDER BY d.identifier
            """, (list(set(gateway_ids) | {row[0] for row in sensors}),)).fetchall()
    except psycopg.Error as exc:
        raise CommandError(f"Could not read the rollback registry ({type(exc).__name__}).") from None
    return operator_id, (sites, gateways, twins, sensors, types, devices)


def reconcile(alias, tenant, inventory, verify):
    sites, source_gateways, source_twins, source_sensors, types, source_devices = inventory
    used_sites = {row[1] for row in source_gateways + source_twins}
    location_ids = {}
    for site in used_sites:
        try:
            node_id = UUID(sites[site])
        except (ValueError, TypeError):
            raise CommandError(f"Rollback location {site} needs an Agora site mapping.") from None
        location = locations.location_of_node(node_id)
        if location is None or location.tenant_id != tenant.pk or not location.is_tenant_site:
            raise CommandError(f"Rollback location {site} does not map to an operating site of the Agora tenant.")
        location_ids[site] = location.pk

    # A gateway's own Device can refer to its gateway facet. A standalone
    # sensor has no equivalent in the current destination schema.
    gateway_ids = {row[0] for row in source_gateways}
    twin_sites = {row[0]: row[1] for row in source_twins}
    gateway_sites = {row[0]: row[1] for row in source_gateways}
    device_gateways = {pk: pk for pk in gateway_ids}
    for device, gateway, twin in source_sensors:
        gateway = device if gateway is None else gateway
        if device in gateway_ids and gateway != device:
            raise CommandError(f"Rollback device {device} is both a gateway and a sensor relayed by another gateway.")
        if gateway not in gateway_ids or (twin is not None and twin_sites.get(twin) != gateway_sites[gateway]):
            raise CommandError(f"Rollback sensor {device} has no compatible in-scope gateway/twin binding.")
        device_gateways[device] = gateway

    if not source_devices and not source_twins:
        raise CommandError("No registry configuration found for the mapped jungleSTEM sites.")

    def match(model, key, expected):
        rows = model.objects.using(alias)
        if verify:
            row = rows.get(**key)
        else:
            row, _ = rows.get_or_create(**key, defaults=expected)
        if any(getattr(row, field) != value for field, value in expected.items()):
            raise CommandError(f"{model.__name__} {key} differs from the rollback registry.")
        return row.pk

    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        if verify:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        else:
            cursor.execute("""
                LOCK TABLE registry_device_type, registry_gateway, registry_device, registry_twin, registry_sensor
                IN SHARE ROW EXCLUSIVE MODE
            """)
        type_ids = {slug: match(DeviceType, {"key": slug}, {"label": name}) for slug, name in types.items()}
        gateways = {
            # The rollback registry gateway has no Minew hostname column. The device
            # identifier is that hostname (serial or MAC written without colons).
            pk: match(Gateway, {"identifier": identifier}, {
                "location_id": location_ids[site], "hostname": identifier,
            })
            for pk, site, identifier in source_gateways
        }
        twins = {
            # label stays the tranche-1 display "{code} — {name}". code is the legacy site code.
            pk: match(Twin, {"location_id": location_ids[site], "label": f"{code} — {name}"}, {"code": code})
            for pk, site, code, name in source_twins
        }
        devices = {
            pk: match(Device, {"identifier": identifier}, {
                "device_type_id": type_ids[slug], "gateway_id": gateways[device_gateways[pk]],
            })
            for pk, identifier, slug in source_devices
        }
        identifiers = {pk: identifier for pk, identifier, _ in source_devices}
        sensors = {
            pk: match(Sensor, {"device_id": devices[pk], "key": identifiers[pk]}, {
                "twin_id": twins[twin] if twin is not None else None,
            })
            for pk, _, twin in source_sensors
        }
        # Compare all destination rows for this deployment, including any
        # unexpected extras. Each mapped row was independently read above.
        tenant_sites = [row.pk for row in locations.location_rows() if row.tenant_id == tenant.pk]
        inventories = (
            (DeviceType.objects.all(), type_ids),
            (Gateway.objects.filter(location_id__in=tenant_sites), gateways),
            (Device.objects.filter(gateway_id__in=gateways.values()), devices),
            (Twin.objects.filter(location_id__in=tenant_sites), twins),
            (Sensor.objects.filter(device_id__in=devices.values()), sensors),
        )
        for queryset, expected in inventories:
            actual = set(queryset.using(alias).values_list("pk", flat=True))
            if actual != set(expected.values()) or len(actual) != len(expected):
                raise CommandError(f"{queryset.model.__name__} inventory differs from the rollback registry.")
    return tuple(len(rows) for _, rows in inventories)


class Command(BaseCommand):
    help = "Reconcile jungleSTEM's Canopy registry using the legacy read-only URL and Agora migration login."

    def add_arguments(self, parser):
        parser.add_argument("--verify", action="store_true", help="Only compare the two registries.")

    def handle(self, *, verify, **options):
        if settings.AGORA_DB_ALIAS != "default":
            raise CommandError("Use the consolidated migration login through DATABASE_URL.")
        tenant = tenancy.deployment_tenant()
        if not tenant or tenant.slug != "junglestem" or not tenant.is_active:
            raise CommandError("An active jungleSTEM deployment is required.")
        root = tenancy.root_of(tenant)
        if not root.is_active:
            raise CommandError("The jungleSTEM corporate node must be active.")
        dsn = os.environ.get("LEGACY_CANOPY_DATABASE_URL")
        if not dsn:
            raise CommandError("Set LEGACY_CANOPY_DATABASE_URL to the rollback database's read-only login.")
        loaded = source_registry(dsn)
        if loaded is None:
            self.stdout.write("The legacy Canopy registry is empty; there is nothing to reconcile.")
            return
        operator_id, inventory = loaded
        try:
            counts = reconcile(settings.AGORA_DB_ALIAS, tenant, inventory, verify)
        except (DataError, IntegrityError, DeviceType.DoesNotExist, Gateway.DoesNotExist, Device.DoesNotExist,
                Twin.DoesNotExist, Sensor.DoesNotExist, Twin.MultipleObjectsReturned) as exc:
            raise CommandError(f"The destination registry could not be matched ({type(exc).__name__}).") from None
        self.stdout.write(f"Rollback operator company {operator_id} -> corporate node {root.pk} (tenant {tenant.pk})")
        self.stdout.write("Verified jungleSTEM registry: "
                          + ", ".join(f"{label}={count}" for label, count in zip(
                              ("device types", "gateways", "devices", "twins", "sensors"), counts, strict=True,
                          )))
