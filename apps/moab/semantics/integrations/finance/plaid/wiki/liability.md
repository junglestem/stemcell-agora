# liability

One liability object from `POST /liabilities/get`. The payload is one element of `liabilities.credit`, `liabilities.mortgage`, `liabilities.student`, `liabilities.loan`, or `liabilities.line_of_credit` in `raw/liabilities-get.txt`. The pinned text says those arrays are credit cards, mortgages, student loans, closed-end loans, and lines of credit, and that each account contains one liability. The collector stages the object Plaid returned. It does not reshape the five types into one record. No single FIBO class covers all five. A payment amount on the object is a monetary amount, which FIBO defines as MonetaryAmount (https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount). This page does not redefine that class.

Preferred label: Plaid liability
Synonyms: loan liability, credit liability

## Fields

### source_record

The collector's record key: the `account_id` when Plaid sent one, otherwise the liability kind and the index in that array. The read catalog adds this key beside the payload. The row's account scope is the Item id.

Preferred label: liability record key
Synonyms: staged liability key, liability key

### account_id

The account this liability belongs to. Bottom-up, it is the payload field `account_id` in `raw/liabilities-get.txt`. The pinned text says each account contains one liability. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: account identifier
Synonyms: plaid account id, liability account
Alignment: https://schema.org/identifier

### minimum_payment_amount

The minimum payment due for the next billing cycle, on a credit card, student loan, or line of credit. Bottom-up, it is the payload field `minimum_payment_amount` in `raw/liabilities-get.txt`. The pinned text says a mortgage does not use this field. The read catalog projects it as a decimal. A mortgage's next payment is `next_monthly_payment`. This number is aligned to FIBO's MonetaryAmount.

Preferred label: minimum payment
Synonyms: minimum due, next minimum
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### next_monthly_payment

The amount of the next mortgage payment. Bottom-up, it is the payload field `next_monthly_payment` in `raw/liabilities-get.txt`. The pinned text says this is the mortgage's next payment. The read catalog projects it as a decimal. Credit, student, and line-of-credit rows leave it empty. This number is aligned to FIBO's MonetaryAmount.

Preferred label: next mortgage payment
Synonyms: mortgage payment, next monthly amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### next_payment_amount

The amount of the next scheduled payment on a closed-end loan or a line of credit. Bottom-up, it is the payload field `next_payment_amount` in `raw/liabilities-get.txt`. The pinned text says this is the next scheduled payment. The read catalog projects it as a decimal. This number is aligned to FIBO's MonetaryAmount.

Preferred label: next scheduled payment
Synonyms: next payment amount, scheduled payment
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### next_payment_due_date

The due date of the next payment. Bottom-up, it is the payload field `next_payment_due_date` in `raw/liabilities-get.txt`. The pinned text says the date is `YYYY-MM-DD`, and that it is null when a credit card or student loan does not expect a payment. This field cites no standard term.

Preferred label: next payment due date
Synonyms: payment due date, due date

### last_payment_amount

The amount of the last payment. Bottom-up, it is the payload field `last_payment_amount` in `raw/liabilities-get.txt`. The pinned text says this is the last or most recent payment. The read catalog projects it as a decimal. This number is aligned to FIBO's MonetaryAmount.

Preferred label: last payment amount
Synonyms: previous payment, most recent payment
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### last_payment_date

The date of the last payment. Bottom-up, it is the payload field `last_payment_date` in `raw/liabilities-get.txt`. The pinned text says the date is `YYYY-MM-DD`. This field cites no standard term.

Preferred label: last payment date
Synonyms: previous payment date, most recent payment date

### last_statement_balance

The total owed as of the last statement, on a credit card, student loan, or line of credit. Bottom-up, it is the payload field `last_statement_balance` in `raw/liabilities-get.txt`. The pinned text says this is the total owed on that statement. The read catalog projects it as a decimal. A mortgage does not use this field. This number is aligned to FIBO's MonetaryAmount.

Preferred label: last statement balance
Synonyms: statement balance, last statement amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### last_statement_issue_date

The date of the last statement, on a credit card, student loan, or line of credit. Bottom-up, it is the payload field `last_statement_issue_date` in `raw/liabilities-get.txt`. The pinned text says the date is `YYYY-MM-DD`. This field cites no standard term.

Preferred label: last statement date
Synonyms: statement date, statement issued

### interest_rate_percentage

The interest rate on a student loan, as a percentage. Bottom-up, it is the payload field `interest_rate_percentage` in `raw/liabilities-get.txt`. The pinned text says this is the student loan's interest rate. Credit-card APR objects are staged as `liability_apr`. A mortgage, closed-end loan, or line of credit uses `interest_rate` instead. This field cites no standard term.

Preferred label: student interest rate
Synonyms: student loan rate, loan percentage

### interest_rate

The interest rate percentage on a mortgage, closed-end loan, or line of credit. Bottom-up, it is `interest_rate.percentage` in `raw/liabilities-get.txt`. The pinned text says the percentage is the interest payable on the loan, not an APR schedule, and that `interest_rate.type` says whether it is fixed or variable. The read catalog projects the percentage as a decimal named `interest_rate`. This field cites no standard term.

Preferred label: loan interest rate
Synonyms: mortgage rate, interest percentage

### is_overdue

Whether a payment is currently overdue, when the institution reports it. Bottom-up, it is the payload field `is_overdue` in `raw/liabilities-get.txt`. The pinned text says availability is limited and that the field is on credit cards and student loans. This field cites no standard term.

Preferred label: overdue payment
Synonyms: payment overdue, past due

## Notes

Account numbers, origination amounts, escrow, loan terms, and the APR array stay on the payload. Each APR object is also staged as `liability_apr`. An Item without the product, or a `PRODUCT_NOT_READY` response without `Retry-After`, yields no liability rows from that read. The collector asks again on its ordinary cadence. The accounts, balances, and transactions from the same poll still stage.
