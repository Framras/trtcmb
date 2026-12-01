## Trtcmb

TR Turkish Central Bank EVDS web services integration of economic data for ErpNext

### Description

ERPNext custom app for importing "Exchange, rates, Daily, (Converted, to, TRY)" series for enabled currencies in an ERPNext instance

The system-wide EVDS service path is set in TR TCMB EVDS Integration Setting. It defaults to the EVDS3 root
`https://evds3.tcmb.gov.tr/igmevdsms-dis`; a migrate moves an old `evds2.tcmb.gov.tr` path to it. The EVDS API key
(from your profile on evds3.tcmb.gov.tr) is sent in the `key` HTTP header.

Each ERPNext Company should define their integration code, integration start date save these settings and initiate integration. (DocType=TR TCMB EVDS Integration Company Setting)

Checks currencies enabled in your ERPNext instance against the currencies announced by TCMB. The currency exchange rates are legally accepted rates.

Checks existing Currency Exchange rates in ERPNext against TCMB rates and updates with rates are received from TCMB.

Can handle for updates beyond 30 days' data via background jobs

### Code layout

| Module | Role |
| --- | --- |
| `trtcmb/rates.py` | Pure logic, no Frappe: dates, series codes, rate options, recording rules (strategy) |
| `trtcmb/evds.py` | HTTP adapters: EVDS3 client and daily XML bulletin, one pooled session with retry/back-off |
| `trtcmb/importer.py` | Frappe layer: `RateImporter` (one run, checkpointed per batch) and `CurrencyExchangeStore` |
| `trtcmb/api.py`, `trtcmb/tasks.py` | Whitelisted trigger and the 15-minute scheduler |

Tests: `bench --site <site> run-tests --app trtcmb`. `test_rates.py` and `test_evds.py` also run with plain
`python -m pytest` because they do not import Frappe.

### Known Issues

* please report any issues you encounter

### Installation

Go to your folder containing bench and run:

bench get-app https://github.com/Framras/trtcmb.git

At the same prompt run:

bench --site [your_site_name] install-app trtcmb

### Update

Go to the app folder and run:

git pull https://github.com/Framras/trtcmb.git

Go to your folder containing bench and run:

bench build

bench migrate

#### License

MIT
