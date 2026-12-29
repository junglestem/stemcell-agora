# liability_apr

One annual percentage rate from a credit card or a line of credit. The payload is one `APR` object from the `aprs` array on a liability in `raw/liabilities-get.txt` (`POST /liabilities/get`). The pinned text says the array is the interest rates that apply to the account, and that it is empty when the issuer does not provide APR data. The collector stages each object unchanged. No FIBO class is this rate schedule. The percentage is not a monetary amount.

Preferred label: Plaid APR
Synonyms: annual percentage rate, card APR

## Fields

### source_record

The collector's record key: the liability record key, a colon, and this APR's index in that account's `aprs` array. The read catalog adds this key beside the payload. The row's account scope is the Item id.

Preferred label: APR record key
Synonyms: staged APR key, rate key

### apr_percentage

The annual percentage rate applied to this balance type. Bottom-up, it is the payload field `apr_percentage` in `raw/liabilities-get.txt`. The pinned text says this is the annual percentage rate applied. The read catalog projects it as a decimal. This field cites no standard term.

Preferred label: APR percentage
Synonyms: interest percentage, rate percent

### apr_type

The balance this rate applies to. Bottom-up, it is the payload field `apr_type` in `raw/liabilities-get.txt`. The pinned enum is `balance_transfer_apr`, `cash_apr`, `penalty_apr`, `purchase_apr`, and `special`. This field cites no standard term.

Preferred label: APR type
Synonyms: rate type, balance type

### balance_subject_to_apr

The amount of money subject to this rate when a balance was carried past the due date. Bottom-up, it is the payload field `balance_subject_to_apr` in `raw/liabilities-get.txt`. The pinned text says how the issuer calculates it can vary. The read catalog projects it as a decimal. FIBO's MonetaryAmount is an amount of money in monetary units (https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount). This number is aligned to that class.

Preferred label: balance subject to APR
Synonyms: subject balance, APR balance
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### interest_charge_amount

The interest charged from the last statement for this rate. Bottom-up, it is the payload field `interest_charge_amount` in `raw/liabilities-get.txt`. The pinned text says this is the money charged due to interest from the last statement. The read catalog projects it as a decimal. This number is the same FIBO MonetaryAmount.

Preferred label: interest charge
Synonyms: interest charged, finance charge
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

## Notes

The parent liability row keeps the `aprs` array on its payload. A mortgage or student loan has no `aprs` array, so it has no APR rows. The mortgage and closed-end loan rate is `interest_rate` on the liability row.
