# QuickBooks Online

The collector addresses one realm under `/v3/company/{realm}` and sends `minorversion=75` on every read. The Intuit v75 XSDs under `raw/` enumerate the object types. The query guide describes paged reads. Schema membership describes types the collector attempts. Coverage for each realm depends on Intuit's response. A rejected type can stage a failed fact while other types settle.

The collector unwraps `QueryResponse.<Entity>[]` for GET queries. `CompanyInfo` and `Preferences` use dedicated GET reads whose response objects carry the same names. List entities selected for all-status sweeps use `Active IN (true, false)`. Other queries have no date window. Budget-limited sweeps resume from the saved cursor. Only a completed trusted list sweep can retire missing snapshot keys.

Rows are scoped to the requested company. A conflicting realm identifier fails the read. Each dataset page describes the read-catalog projection. All other fields in the returned object remain staged on the payload. Shared customer and payment meanings are in `finance/terms/`. The wiki supplies draft descriptors.

Bottom-up, the wiki uses the staged payload and the pinned vendor reference. Top-down, field mappings reference shared terms and borrow standard alignments where they fit.

Preferred label: QuickBooks Online
Synonyms: QBO, Intuit bookkeeping
