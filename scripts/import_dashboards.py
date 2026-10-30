"""
Re-import the exported dashboard ZIPs from ./dashboards into Superset.

    docker compose run --rm tools python scripts/import_dashboards.py

Use this instead of bootstrap.py if you only want the saved dashboards back
(e.g. on a fresh Superset). The taxi data must already be loaded.

Superset never exports database passwords (they appear as XXXXXXXXXX in the
ZIP), so we pass them in from .env. This is the same as uploading the ZIP via
Dashboards > Import in the UI and typing the password when prompted.
"""
import glob
import json
import os
import zipfile

from superset_api import SupersetClient

PASSWORDS = {
    "NYC_Taxi_PostgreSQL.yaml": os.environ["TAXI_PG_PASSWORD"],
    "NYC_Taxi_ClickHouse.yaml": os.environ["TAXI_CH_PASSWORD"],
}


def main():
    api = SupersetClient()
    api.wait_until_healthy()
    api.login(os.environ["SUPERSET_ADMIN_USER"], os.environ["SUPERSET_ADMIN_PASSWORD"])

    for path in sorted(glob.glob("dashboards/*.zip")):
        # The password map is keyed by the database YAML's path inside the ZIP,
        # *without* the top-level "dashboard_export_<timestamp>/" folder,
        # e.g. "databases/NYC_Taxi_PostgreSQL.yaml".
        names = zipfile.ZipFile(path).namelist()
        passwords = {n.split("/", 1)[1]: PASSWORDS[os.path.basename(n)] for n in names
                     if "/databases/" in n and os.path.basename(n) in PASSWORDS}
        with open(path, "rb") as f:
            r = api.s.post(f"{api.url}/api/v1/dashboard/import/",
                           files={"formData": (os.path.basename(path), f, "application/zip")},
                           data={"overwrite": "true", "passwords": json.dumps(passwords)})
        api._check(r)
        print(f"imported {path}")


if __name__ == "__main__":
    main()
