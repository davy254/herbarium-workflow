"""Smoke test for the export-batch API (Step 8), run against a REAL server and database.

    python scripts/smoke_test_step8.py
    python scripts/smoke_test_step8.py https://mgrs-validator-backend.onrender.com

Log in as an ADMIN. The script creates three test specimens, exports two of them in a batch,
confirms one as imported into BRAHMS, then re-opens and deletes its specimens so your data stays
clean. One empty export batch labelled "SMOKE TEST (safe to ignore)" stays behind: there is no
endpoint that deletes a batch.

Run it BEFORE using Export for real: it also proves the new SQL works on PostgreSQL.
"""
import getpass
import sys
import uuid

import requests

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:5000").rstrip("/")
failures = 0


def check(label, condition, detail=""):
    global failures
    print(("PASS  " if condition else "FAIL  ") + label + ("" if condition else f"   -> {detail}"))
    if not condition:
        failures += 1


def main():
    email = input("Admin email: ").strip()
    password = getpass.getpass("Password: ")
    r = requests.post(f"{BASE}/api/auth/login", json={"email": email, "password": password}, timeout=90)
    if r.status_code != 200:
        print("Login failed:", r.status_code, r.text)
        return 1
    if r.json()["user"]["role"] != "admin":
        print("Please log in as an admin (the script re-opens and deletes its test specimens at the end).")
        return 1
    H = {"Authorization": f"Bearer {r.json()['token']}"}
    call = lambda method, path, **kw: requests.request(method, BASE + path, headers=H, timeout=90, **kw)

    made = []      # specimen ids to clean up

    def new_processed(n):
        barcode = uuid.uuid4().hex[:20].upper()
        r = call("POST", "/api/specimens", json={
            "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "barcode": barcode, "image_filename": barcode + ".jpg",
            "original_name": f"smoke8-{n}.jpg", "species": f"Smoketestia exportii{n}", "collector": "Smoke Tester",
            "field_number": f"S8-{n}", "final_mgrs": "37MBU1234567890", "elevation_m": 1500 + n})
        if r.status_code != 201:
            raise RuntimeError("could not create a test specimen: " + r.text)
        sp = r.json()["specimen"]
        made.append(sp["id"])
        r = call("PATCH", f"/api/specimens/{sp['id']}", json={"version": sp["version"], "status": "processed"})
        if r.status_code != 200:
            raise RuntimeError("could not mark the test specimen processed: " + r.text)
        return r.json()["specimen"]

    status_of = lambda sid: call("GET", f"/api/specimens/{sid}").json()["specimen"]["status"]

    try:
        a, b, c = new_processed(1), new_processed(2), new_processed(3)

        r = call("POST", "/api/exports", json={"specimen_ids": ["not-an-id"]})
        check("export: a bad id is refused (400)", r.status_code == 400, r.text)

        r = call("POST", "/api/exports", json={"specimen_ids": [a["id"], b["id"]], "label": "SMOKE TEST (safe to ignore)"})
        j = r.json()
        check("export: 201 with a batch and both specimens", r.status_code == 201 and len(j.get("specimens", [])) == 2, r.text)
        if r.status_code != 201:
            return 1
        batch = j["batch"]["id"]
        check("export: rows carry what the workbook needs", {"barcode", "image_filename", "species", "final_mgrs", "elevation_m", "institute_code"} <= set(j["specimens"][0]), j["specimens"][0].keys())
        check("export: both are 'exported', the third is still 'processed'",
              status_of(a["id"]) == "exported" and status_of(b["id"]) == "exported" and status_of(c["id"]) == "processed")

        r = call("POST", "/api/exports", json={"specimen_ids": [a["id"]]})
        check("export: the same specimen cannot be exported twice (409)", r.status_code == 409 and r.json().get("code") == "nothing_to_export", r.text)

        r = call("GET", "/api/exports")
        mine = [x for x in r.json().get("items", []) if x["id"] == batch]
        check("list: the batch is listed with live counts", r.status_code == 200 and mine and mine[0]["exported_count"] == 2 and mine[0]["in_brahms_count"] == 0, r.text)
        r = call("GET", f"/api/exports/{batch}")
        check("get: the same two rows come back (so the workbook can be rebuilt)", r.status_code == 200 and len(r.json()["specimens"]) == 2, r.text)
        r = call("GET", f"/api/specimens?batch={batch}")
        check("queue: ?batch= lists the batch's specimens", r.status_code == 200 and r.json()["total"] == 2, r.text)

        r = call("POST", f"/api/exports/{batch}/confirm", json={"barcodes": [a["barcode"].lower(), "NOTINBATCH"]})
        j = r.json()
        check("confirm: one confirmed, one still waiting, the unknown barcode is reported",
              r.status_code == 200 and j["confirmed"] == 1 and j["still_exported"] == 1 and j["unknown_barcodes"] == ["NOTINBATCH"], r.text)
        check("confirm: statuses are 'in_brahms' and 'exported'", status_of(a["id"]) == "in_brahms" and status_of(b["id"]) == "exported")
        r = call("POST", f"/api/exports/{batch}/confirm", json={"barcodes": []})
        check("confirm: an empty barcode list is refused (400)", r.status_code == 400, r.text)

        r = call("GET", f"/api/specimens/{a['id']}/events")
        trail = [(e["from_status"], e["to_status"]) for e in r.json().get("events", [])]
        check("events: the audit trail ends processed -> exported -> in_brahms", trail[-2:] == [("processed", "exported"), ("exported", "in_brahms")], trail)

        sp = call("GET", f"/api/specimens/{a['id']}").json()["specimen"]
        r = call("PATCH", f"/api/specimens/{a['id']}", json={"version": sp["version"], "species": "Edited after export"})
        check("locked: an in-BRAHMS specimen cannot be edited (409)", r.status_code == 409 and r.json().get("code") == "locked", r.text)

        r = call("POST", f"/api/exports/{batch}/confirm", json={})
        check("confirm: whole batch finishes the rest", r.status_code == 200 and r.json()["confirmed"] == 1 and r.json()["still_exported"] == 0, r.text)

        r = call("POST", "/api/exports", json={"specimen_ids": [c["id"]]})
        check("export again: the third specimen goes into a NEW batch", r.status_code == 201 and r.json()["batch"]["id"] != batch, r.text)

        for sid in (a["id"], b["id"], c["id"]):       # admin re-open puts them back so they can be deleted
            sp = call("GET", f"/api/specimens/{sid}").json()["specimen"]
            r = call("POST", f"/api/specimens/{sid}/status", json={"version": sp["version"], "status": "processed"})
            check(f"admin re-open: {sp['status']} -> processed", r.status_code == 200 and r.json()["specimen"]["status"] == "processed", r.text)
    finally:
        for sid in made:
            r = call("DELETE", f"/api/specimens/{sid}")
            check("cleanup: test specimen deleted", r.status_code == 200, r.text)

    print("\nALL CHECKS PASSED" if failures == 0 else f"\n{failures} CHECK(S) FAILED")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
