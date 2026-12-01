# SYNTHETIC test data (text PDF)

Everything in this folder is invented for tests. It describes the same fictional company as
`../synthetic_acme/` ("Acme Widgets") and contains no real names, addresses, credentials or infrastructure.
Addresses use the documentation range `192.0.2.0/24`.

| File | Format | Built with |
|---|---|---|
| `network_standard.pdf` | PDF with a text layer, two pages, one table | fpdf2 |

`tests/test_extraction_regression.py` pins what `pypdf` reads from it (INF-11), so an update of the PDF parser
is tested on a real file before it merges. The scanned (image-only) PDF lives in `../synthetic_scanned/`.
