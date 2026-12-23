# exchangerate

The collector stages this data as `exchangerate`. One `ExchangeRate` from the company query. See `raw/Finance.xsd.txt`. Intuit returns the currency pair and date in place of an object id.

Preferred label: QuickBooks exchange rate
Synonyms: currency conversion rate, QBO FX rate

## Fields

### source_record

Source currency code, target currency code, and as-of date joined with colons.

Preferred label: QuickBooks exchange rate record key
Synonyms: collector key, staged identifier

### source

`SourceCurrencyCode` supplies this projection. Currency being converted from.

Preferred label: source currency
Synonyms: base currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

### target

`TargetCurrencyCode` supplies this projection. Currency being converted to.

Preferred label: target currency
Synonyms: quote currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

### as_of

`AsOfDate` supplies this projection. Date for which the rate applies.

Preferred label: rate effective date
Synonyms: as-of date

### rate

`Rate` supplies this projection. Exchange rate relating source to target currency.

Preferred label: exchange rate
Synonyms: conversion factor

### updated

`MetaData.LastUpdatedTime` supplies this projection. Latest modification timestamp from Intuit metadata when present.

Preferred label: last modified time
Synonyms: last update timestamp
Alignment: https://purl.org/dc/terms/modified
