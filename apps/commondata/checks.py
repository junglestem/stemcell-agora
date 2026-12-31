"""Pre-ship validation of authored declaration metadata."""

from django.core.checks import Error, Tags, register


@register(Tags.models)
def declaration_conformance(app_configs=None, **kwargs):
    from apps.moab.services import staged_projection_paths

    from .collector.declarations import field_minimum, payload_shapes, projection_errors, shape_errors

    shapes = payload_shapes()
    problems = list(shape_errors(shapes))
    if not problems:
        problems.extend(projection_errors(shapes, staged_projection_paths(shapes), field_minimum()))
    return [Error(problem, id="commondata.E001") for problem in problems]
