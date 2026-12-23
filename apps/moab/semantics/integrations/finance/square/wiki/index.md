# Square

Square REST v2 requests send `Square-Version: 2026-11-18`. The pinned reads are in `raw/`. The collector retains individual objects and uses their Square ids for record keys. Production and sandbox have separate hosts. The demo twin is outside this poll.

The collector reads every returned location, including inactive ones. Payment and payout reads run per location with a 1970 start to bypass the API's default one-year window. If the location list is empty those reads omit the location filter, leaving the vendor default in effect. Order searches use up to ten returned location ids at a time with no date filter, so an empty location list produces no order searches. Customers, subscriptions, and bank accounts have no location filter. A page cap fails the poll instead of returning a partial list.

The location id scopes a location itself. The payload location id supplies site scope for orders, payments, subscriptions, and payouts and is required on those rows. Customer and bank account rows can be untagged. Shared customer and payment meanings are in `finance/terms/`. Square's money integers are minor units of the associated currency. The wiki supplies draft descriptors.

Bottom-up, the wiki uses the staged payload and the pinned vendor reference. Top-down, field mappings reference shared terms and borrow standard alignments where they fit.

Preferred label: Square
Synonyms: Square seller, Square commerce
