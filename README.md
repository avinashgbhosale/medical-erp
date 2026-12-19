# Medical Store ERP

A local, single-app pharmacy ERP for GST billing, batch stock, purchasing and Schedule H prescription records. It runs on Python, Django and an SQLite file; all interface assets are local and work offline.

## Quick start

1. Install Python 3.10 or newer.
2. Download or unzip this project.
3. Double-click `start.bat` on Windows, or run `./start.sh` on Linux/macOS.

On first launch the application installs its three Python packages, creates the database, seeds demo medicines and stock, and starts the server. Sign in with **admin / admin123**, then change the password immediately. The launcher prints the local URL and the LAN URL; devices on the same network can use the LAN address.

`./start.sh --no-browser` starts without opening a browser. Use `./start.sh --port 8081` to choose another port, or add `--no-demo` when creating a fresh database without sample records.

## Backup and features

For a full backup, copy the `data/` directory while the application is stopped, or use **Download backup** from the application (staff access required). It includes the SQLite database and the private application key.

- GST-inclusive MRP billing with CGST/SGST or IGST and Indian financial-year invoice numbering
- FEFO batch allocation, strip/tablet stock, expiry alerts and low-stock reporting
- Purchase bills, supplier/customer records, item master and printable GST invoices
- Schedule H/H1/X prescription register, GSTR-1/GSTR-3B summaries and CSV exports
- Responsive, keyboard-first billing counter and built-in Django administration
