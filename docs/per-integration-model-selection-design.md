# Per-Integration Model Selection — Design Record

> Superseded by [#818](https://github.com/junglestem/stemcell-agora/issues/818). The integration sidecar now offers manual model selection only. The composer uses `model_override` first and falls back to the global `COMPOSER_MODEL`. Migration 0042 preserves existing manual choices and freezes previously effective bakeoff winners into manual overrides. The legacy columns remain available during rollout. [PR #819](https://github.com/junglestem/stemcell-agora/pull/819) records the migration and production freeze inventory.

Configure → Integrations uses the registry in `public.composer_model` for the manual dropdown and the model half of each integration indicator. A new integration uses the global default until an owner chooses a model. Queries spanning multiple integrations use the global default.

The original design and measurement record remain available in [#345](https://github.com/junglestem/stemcell-agora/issues/345) and this document’s Git history.
