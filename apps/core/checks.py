from collections.abc import Mapping

from django.apps import apps
from django.core.checks import Error, register


@register()
def dictionary_metadata(app_configs=None, **kwargs):
    errors = []
    plain_keys = {"plain_label", "plain_description"}
    models = apps.get_models() if app_configs is None else (
        model for config in app_configs for model in config.get_models()
    )
    for model in models:
        if not model.__module__.startswith("apps."):
            continue
        declared = model.__dict__
        if any(not isinstance(declared.get(key, ""), str) for key in plain_keys):
            errors.append(Error("Model plain metadata must be text.", obj=model, id="core.E001"))
        annotations = declared.get("field_documentation", {})
        names = {field.name for field in (*model._meta.concrete_fields, *model._meta.many_to_many)}
        if not isinstance(annotations, Mapping) or any(
            name not in names or not isinstance(note, Mapping)
            or any(key not in plain_keys or not isinstance(value, str) for key, value in note.items())
            for name, note in annotations.items()
        ):
            errors.append(Error("Field documentation must map declared fields to plain text metadata.",
                                obj=model, id="core.E002"))
    return errors
