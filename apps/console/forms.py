from django import forms

from apps.locations import services as locations

COUNTRY = forms.CharField(max_length=2, min_length=2, label="Country (2 letters)", widget=forms.TextInput(attrs={"style": "min-width:5rem;width:5rem"}))


class InviteForm(forms.Form):
    name = forms.CharField(max_length=200)
    email = forms.EmailField()


class TenantForm(forms.Form):
    name = forms.CharField(max_length=200, label="Tenant name")
    slug = forms.SlugField(max_length=40, required=False, help_text="Optional; derived from the name")
    owner_name = forms.CharField(max_length=200, label="First owner's name")
    owner_email = forms.EmailField(label="First owner's email")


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
    timezone = forms.CharField(max_length=64, label="Time zone (IANA)", initial="UTC")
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
    kind = forms.ChoiceField(choices=locations.SITE_KIND_CHOICES)
