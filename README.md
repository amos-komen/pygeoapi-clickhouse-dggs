# pygeoapi ClickHouse DGGS (`pygeoapi-clickhouse-dggs`)

An OGC API – Features spatial data pipeline powered by **ClickHouse**, **pygeoapi**, and **rHEALPix Discrete Global Grid Systems (DGGS)**, paired with an interactive browser dashboard and reproducible Native backup/restore scripts.

---

## Architecture Overview

| Layer | Technology | Role | Default Endpoint / Target |
| :--- | :--- | :--- | :--- |
| **Storage & Spatial Indexing** | ClickHouse + `rhealpix-dggs` | Stores vector/attribute collections indexed by rHEALPix cell IDs for fast spatial and attribute queries | `127.0.0.1:9000` (`dggs_project`) |
| **OGC API – Features** | `pygeoapi` (custom ClickHouse provider) | Exposes collections over OGC API – Features with `bbox`, pagination (`limit`/`offset`), and CQL filtering | `http://localhost:5000` |
| **Web Visualization** | Static HTML/JS (`ogc_dashboard.html`) | Interactive map dashboard with layer toggles, bounding-box queries, CQL filters, and pagination controls | `http://localhost:8000/ogc_dashboard.html` |
| **Backup & Portability** | Bash scripts + `git bundle` | Exports/imports ClickHouse schemas (`.sql`) and binary data (`FORMAT Native`) and maintains offline Git bundles | `scripts/backup_clickhouse_dggs.sh`, `scripts/restore_clickhouse_dggs.sh` |

### Collections & Datasets
The `dggs_project` database serves spatial conservation and land-cover collections (such as `traps`, `pmp_traps`, `stoat_cover`, `ferret_cover`, `basic_ecosystems`, and `pasture_1_5km_buffer`). Raw CSV exports and local backup dumps are excluded from Git via `.gitignore` to keep the repository lightweight.

---

## Prerequisites

* **OS / Runtime:** Linux or WSL2 (Ubuntu) with Python 3.10+
* **Database:** ClickHouse Server and `clickhouse-client` running locally (`127.0.0.1:9000`)
* **Python Dependencies:** `pygeoapi`, `clickhouse-driver`, `rhealpix-dggs`, `geopy`, `pandas`, `numpy`

---

## Quick Start

### 1. Clone and Activate Python Environment
```bash
git clone [https://github.com/amos-komen/pygeoapi-clickhouse-dggs.git](https://github.com/amos-komen/pygeoapi-clickhouse-dggs.git)
cd pygeoapi-clickhouse-dggs
python3 -m venv venv
source venv/bin/activate
*(Install `pygeoapi`, `clickhouse-driver`, `rhealpix-dggs`, and any project dependencies into `venv` if setting up a fresh machine.)*

### 2. Restore the ClickHouse Database (Fresh Setup)
If you have a backup folder containing `.sql` schema files and `.native` data dumps:
```bash
chmod +x scripts/backup_clickhouse_dggs.sh scripts/restore_clickhouse_dggs.sh
./scripts/restore_clickhouse_dggs.sh /path/to/backup_dir
