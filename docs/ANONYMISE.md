# Making real data anonymous

Before you share data to get help, report a problem or show an example, make
an anonymous copy. It works on two kinds of file:

- a RiskMesh data export (*File > Export data (JSON)…*), or a part of one;
- your own assessment sheet (.xlsx), as you would import it.

In the desktop application: *File > Anonymise a file…*. On the command line:

```
riskmesh anonymise register.xlsx register-anonymous.xlsx --key register-key.csv
riskmesh anonymise export.json export-anonymous.json
```

The original is never changed, and an existing file is never overwritten.

## What changes

- **Names, descriptions, notes, e-mails, codes, LEIs and numbers** become
  pseudonyms: *Risk 3*, *Unit 2*, *Person 5*, *Text 14*, `person5@example.org`,
  `C003`, `BU-0003`. The same text gets the same pseudonym everywhere in the
  file, so a risk still belongs to its unit and an owner to their risks. An
  invented LEI has valid check digits and the prefix 0000, which is never
  issued.
- **Ids** that are RiskMesh's own (random UUIDs) stay. Any other id gets a
  pseudonym, the same where it is referred to.
- **Amounts** are multiplied by one random factor between 0.3 and 3, which is
  not shown. Their level is hidden, but their ratios stay, so every calculation
  has the same shape: the expected loss is the same factor larger or smaller.
  `--keep-amounts` leaves them as they are; `--factor` chooses the factor.
  Risks assessed on levels 1-5 get their amounts from your scoring scale,
  which is not in the file.
- **Archived files** (scans, findings lists and sheets as received) are left
  out of an export. Their content cannot be made anonymous.

## What stays

What cannot identify anyone by its form: dates, frequencies, levels, shares,
the fixed values of the data model (statuses, types, regulations), ATT&CK IDs,
ISO 27001 Annex A references and CVE numbers. Single lower-case words that are
not names or text (a category such as *cyber*) also stay. They are listed when
the copy is made, so you can check that none of them gives you away.

A sheet is written as a new workbook with values only: no formulas (their last
values), comments, hidden sheets, sheet names or document properties such as
the author. Its header row stays, so it can still be imported. In a column it
does not recognise, a number of 1,000 or more is treated as an amount.

## The key

`--key FILE` (or *Yes* in the desktop application) writes which pseudonym was
which, as CSV. With it you can read an answer about *Risk 3* as your own risk.
Keep it yourself: it undoes the anonymisation.

## Before you share

Open the result and look through it. The anonymisation decides by the form of
a value and the name of its field. A customer's name typed into a field that
usually holds a fixed value is not something it can know about.
