from django import forms

from apps.locations import services as locations

COUNTRY = forms.CharField(max_length=2, min_length=2, label="Country (2 letters)", widget=forms.TextInput(attrs={"style": "min-width:5rem;width:5rem"}))


class InviteForm(forms.Form):
    name = forms.CharField(max_length=200)
    email = forms.EmailField()


class RenameForm(forms.Form):
    name = forms.CharField(max_length=200)


class LocationForm(forms.Form):
    """Location facts. Contacts and external references are line-oriented text (one per line) to keep the page light."""

    name = forms.CharField(max_length=200)
    address_line1 = forms.CharField(max_length=200, label="Address")
    address_line2 = forms.CharField(max_length=200, required=False, label="Address line 2")
    city = forms.CharField(max_length=100)
    region = forms.CharField(max_length=100, required=False, label="State / region")
    postal_code = forms.CharField(max_length=20, required=False, label="Postal code")
    country = COUNTRY
    timezone = forms.ChoiceField(choices=[(z, z) for z in locations.timezone_names()], label="Time zone", initial="UTC")
    contacts = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}), label="Shipping contacts", help_text="One per line: name | email | phone | role")
    external_refs = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), label="External references", help_text="One per line: system = id")

    @staticmethod
    def parse_contacts(text: str) -> list[dict]:
        out = []
        for line in (text or "").splitlines():
            if line.strip():
                parts = [p.strip() for p in line.split("|")] + ["", "", "", ""]
                out.append(dict(zip(("name", "email", "phone", "role"), parts[:4])))
        return out

    @staticmethod
    def parse_refs(text: str) -> dict:
        out = {}
        for line in (text or "").splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                if key.strip():
                    out[key.strip()] = value.strip()
        return out

    def facts(self) -> dict:
        d = dict(self.cleaned_data)
        d["contacts"] = self.parse_contacts(d.get("contacts", ""))
        d["external_refs"] = self.parse_refs(d.get("external_refs", ""))
        return d

    @classmethod
    def from_location(cls, loc) -> "LocationForm":
        initial = {f: getattr(loc, f) for f in ("name", "address_line1", "address_line2", "city", "region", "postal_code", "country", "timezone")}
        initial["contacts"] = "\n".join(" | ".join(c.get(k, "") for k in ("name", "email", "phone", "role")) for c in loc.contacts)
        initial["external_refs"] = "\n".join(f"{k} = {v}" for k, v in loc.external_refs.items())
        return cls(initial=initial)


class SiteForm(LocationForm):
    """A new site. It is linked to a company chosen from a dropdown of the Company list (the tenant company, or a client company): the tenant
    company's sites are the tenant's own (production site or facility), a client company's are client sites."""

    company = forms.ChoiceField(choices=[])
    kind = forms.ChoiceField(choices=[("", "(client sites are always client sites)")] + list(locations.SITE_KIND_CHOICES), required=False,
                             label="Type (tenant sites)")

    def __init__(self, *args, companies=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company"].choices = [(str(n.pk), f"{n.name} (tenant company)" if n.kind == "corporate" else n.name) for n in companies]
        self.root_ids = {str(n.pk) for n in companies if n.kind == "corporate"}

    def clean(self):
        data = super().clean()
        if data.get("company") in self.root_ids and not data.get("kind"):
            self.add_error("kind", "Choose a production site or a facility for a tenant site.")
        return data


    kind = forms.ChoiceField(choices=locations.SITE_KIND_CHOICES)


# --- units, containers and patterns (issue #52) ---------------------------------------------------------------------------------
# Quantities stay text so nothing is rounded on the way in; apps.units.services parses and validates them exactly.
NUMBER = {"inputmode": "decimal", "autocomplete": "off"}
SHORT = {"style": "min-width:6rem;width:8rem"}


class _PatternFields(forms.Form):
    int_digits = forms.IntegerField(min_value=1, max_value=12, label="Integer digits", widget=forms.NumberInput(attrs=SHORT))
    scale = forms.IntegerField(min_value=0, max_value=6, label="Decimal places", widget=forms.NumberInput(attrs=SHORT))
    step = forms.CharField(max_length=40, widget=forms.TextInput(attrs=NUMBER | SHORT))
    min_value = forms.CharField(max_length=40, label="Minimum", widget=forms.TextInput(attrs=NUMBER | SHORT))
    max_value = forms.CharField(max_length=40, required=False, label="Maximum", help_text="Blank: as much as the width allows.", widget=forms.TextInput(attrs=NUMBER | SHORT))
    grouping = forms.BooleanField(required=False, label="Group thousands (1,000)")

    def pattern_facts(self) -> dict:
        d = self.cleaned_data
        return {k: d[k] for k in ("int_digits", "scale", "step", "min_value", "max_value", "grouping")}


class UnitForm(_PatternFields):
    """A new unit, with its default pattern."""

    code = forms.CharField(max_length=16, help_text="Lowercase letters, digits, underscores. The stable key; it never changes.")
    name = forms.CharField(max_length=64)
    name_plural = forms.CharField(max_length=64, label="Plural")
    symbol = forms.CharField(max_length=16)
    field_order = ["code", "name", "name_plural", "symbol", "int_digits", "scale", "step", "min_value", "max_value", "grouping"]


class UnitEditForm(forms.Form):
    name = forms.CharField(max_length=64)
    name_plural = forms.CharField(max_length=64, label="Plural")
    symbol = forms.CharField(max_length=16)


class ContainerForm(forms.Form):
    code = forms.CharField(max_length=32, help_text="Lowercase letters, digits, underscores. The stable key; it never changes.")
    name = forms.CharField(max_length=64)
    unit = forms.ChoiceField(choices=())
    default_amount = forms.CharField(max_length=40, widget=forms.TextInput(attrs=NUMBER | SHORT))

    def __init__(self, *args, unit_choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].choices = [("", "Choose a unit")] + list(unit_choices)


class ContainerEditForm(forms.Form):
    name = forms.CharField(max_length=64)
    default_amount = forms.CharField(max_length=40, widget=forms.TextInput(attrs=NUMBER | SHORT))


class PatternForm(_PatternFields):
    """The pattern for one (context, unit[, container]). Saving a key that exists replaces it."""

    context = forms.CharField(max_length=32, help_text="Where it applies: default, fill, threshold, total, or a code a module defines.")
    unit = forms.ChoiceField(choices=())
    container = forms.ChoiceField(choices=(), required=False, help_text="Blank: the unit's own pattern. A container's pattern overrides its unit's.")
    field_order = ["context", "unit", "container", "int_digits", "scale", "step", "min_value", "max_value", "grouping"]

    def __init__(self, *args, unit_choices=(), container_choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].choices = [("", "Choose a unit")] + list(unit_choices)
        self.fields["container"].choices = [("", "None (the unit's pattern)")] + list(container_choices)

    @classmethod
    def from_pattern(cls, pattern, **choices) -> "PatternForm":
        initial = {
            "context": pattern.context, "unit": pattern.unit.code, "container": pattern.container.code if pattern.container_id else "",
            "int_digits": pattern.int_digits, "scale": pattern.scale, "grouping": pattern.grouping,
            **{k: format(getattr(pattern, k).normalize(), "f") for k in ("step", "min_value")},
            "max_value": format(pattern.max_value.normalize(), "f") if pattern.max_value is not None else "",
        }
        return cls(initial=initial, **choices)
