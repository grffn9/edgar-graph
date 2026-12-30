# Form 144: proposed sales

`edgar-graph update` also loads Form 144 and 144/A, the notices that holders of restricted or control stock file when they plan to sell. A notice is not a sale: the shares may never be sold, and an unsold notice doesn't have to be amended.

So notices sit in their own tables (`form144_notice`, `form144_line`) and are called proposed sales everywhere. They never create a role, an insider link or a transaction, don't feed the largest-trade lists, and are not matched to Form 4 trades or added to them.

## What is kept

| Kept | Read from |
|---|---|
| Seller | `headerData/filerInfo/filer/filerCredentials/cik` |
| Company | `formData/issuerInfo/issuerCik` |
| Name of the account the shares are sold for | `formData/issuerInfo/nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold` |
| Class of stock, shares, estimated value, approximate date | `formData/securitiesInformation` (repeats): `securitiesClassTitle`, `noOfUnitsSold`, `aggregateMarketValue`, `approxSaleDate` |
| Rule 10b5-1 plan adoption dates | `formData/noticeSignature//planAdoptionDate` |
| The notice an amendment amends | `headerData//previousAccessionNumber` |

Despite its name, `noOfUnitsSold` is the number of shares proposed for sale.

Never read or stored: addresses, phone numbers, emails, contacts, signatures, brokers and remarks. Also left out:

- **Sales in the past three months.** They are completed sales, and an insider's are already on Form 4.
- **How the shares were acquired.**
- **The seller's relationship to the company.** Roles come from Forms 3, 4 and 5 only.

## Rules

| Case | What happens |
|---|---|
| No seller CIK, no company CIK, or several different seller CIKs | Skipped and recorded in `form144_skipped`. A name is never used instead |
| The seller's CIK is the company's own | Skipped: the notice doesn't identify the seller |
| Malformed XML, XML entities, no securities listed | Skipped and recorded |
| Unreadable or negative numbers, unreadable dates | Stored as empty |
| The date 01/01/1933 | Stored as empty. Filers enter it where they have no date |
| The index lists a notice for both seller and company | Fetched once, by accession number |
| `144/A` | Replaces the notice it names, if seller and company are the same. The latest amendment stands and earlier versions stay visible, greyed |
| `144/A` that names no notice, or one between other parties | Shown as an amendment. Nothing is guessed |
| Two notices with exactly the same contents | Both stay visible, the later one marked "repeat" |

The names in a notice are typed by the filer, and the account can be a trust filed under its trustee's CIK. They only name entities the graph doesn't have yet. The first Form 3, 4 or 5 to name that entity replaces them.

A page or `show` for a past date leaves out notices filed later. The open-data downloads hold `form144_notice` and `form144_line` without the account name and the class of stock, which are free text.

## Days

The quarterly insider data sets have no Form 144, so loading one keeps the notices already there, and `form144_day` records separately which days have them. `update` continues from the last of those days if that was at most 120 days ago. For days already loaded without notices, it fetches only the notices. To fill an older gap, pass `--since`, which also works for quarters already loaded.

The SEC estimates about 32,000 notices a year, so roughly 130 more requests per business day.

## Sources, and what wasn't checked

The SEC publishes the layout as the Form 144 XML Technical Specification, version 2.0 (October 17, 2022), listed on its [technical specifications page](https://www.sec.gov/submit-filings/technical-specifications). It is a zip file and **could not be opened** while writing this. The element names come from:

- the Form 144 parser in [edgartools](https://pypi.org/project/edgartools/) 6.8.0 (`edgar/ownership/form144.py`), which also gives the `MM/DD/YYYY` dates, the namespaces and the 1933 placeholder
- sec-api.io's description of the [Form 144 files](https://sec-api.io/datasets/form-144-files) and its [examples](https://sec-api.io/docs/form-144-restricted-sales-api/python-example), which also give `previousAccessionNumber`

No real filing was read. The tests use invented notices. Check these against sec.gov before relying on them:

- Where `submissionType` and `previousAccessionNumber` sit inside `headerData`. They are found at any depth there.
- Whether `previousAccessionNumber` names the original or the latest version. Both are handled.
- How joint sellers are filed. A notice with several seller CIKs is skipped for now.
- How often the seller's CIK is really someone else's, such as a trustee's. The site shows the account name when it says more than the seller's name.
- The share of notices skipped, in `edgar-graph stats`.
