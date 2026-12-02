"""Smoke test for the specimen API, run against a REAL server and database.

    python scripts/smoke_test_step3.py
    python scripts/smoke_test_step3.py https://mgrs-validator-backend.onrender.com

Log in as an ADMIN. The script creates one test specimen, walks it through the whole
lifecycle, then deletes it, so your data stays clean even if a check fails.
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
    token = r.json()["token"]
    if r.json()["user"]["role"] != "admin":
        print("Please log in as an admin (the script deletes its test specimen at the end).")
        return 1
    H = {"Authorization": f"Bearer {token}"}
    call = lambda method, path, **kw: requests.request(method, BASE + path, headers=H, timeout=90, **kw)

    sha = uuid.uuid4().hex + uuid.uuid4().hex            # 64 hex characters
    barcode = uuid.uuid4().hex[:20].upper()
    spec_id = None

    try:
        r = call("POST", "/api/specimens/check", json={"sha256": sha})
        check("check: new image is not a duplicate", r.status_code == 200 and r.json()["exact"] is None, r.text)

        r = call("POST", "/api/specimens", json={
            "sha256": sha, "barcode": barcode, "image_filename": barcode + ".jpg",
            "original_name": "smoke-test.jpg", "collector": "Smoke Tester", "field_number": "ST-1",
            "species": "Acacia tortilis", "habit": "—", "elevation_m": "1,520"})
        check("create: 201 and claimed as 'processing'", r.status_code == 201
              and r.json()["specimen"]["status"] == "processing"
              and r.json()["specimen"]["claim_active"] is True, r.text)
        if r.status_code != 201:
            return 1
        sp = r.json()["specimen"]
        spec_id, version = sp["id"], sp["version"]
        check("create: elevation '1,520' stored as 1520", sp["elevation_m"] == 1520.0, sp.get("elevation_m"))
        check("create: placeholder dash '—' stored as empty", sp["habit"] is None, sp.get("habit"))

        r = call("POST", "/api/specimens/check", json={"sha256": sha, "collector": "smoke tester", "field_number": "st-1"})
        check("check: same image is now an exact match", r.json()["exact"] and r.json()["exact"]["barcode"] == barcode, r.text)
        r = call("POST", "/api/specimens/check", json={"sha256": uuid.uuid4().hex * 2, "collector": "smoke tester", "field_number": "st-1"})
        check("check: same collector + field number is a soft match", any(s["barcode"] == barcode for s in r.json()["soft"]), r.text)
        r = call("POST", "/api/specimens/check", json={"hashes": [sha, uuid.uuid4().hex * 2]})
        check("check: batch of hashes finds the known one", list(r.json()["matches"]) == [sha], r.text)

        r = call("POST", "/api/specimens", json={"sha256": sha, "barcode": uuid.uuid4().hex[:20].upper(), "image_filename": "other.jpg"})
        check("create: same image again -> 409 with the existing record", r.status_code == 409
              and r.json().get("conflict") == "sha256" and r.json().get("existing"), r.text)
        r = call("POST", "/api/specimens", json={"sha256": uuid.uuid4().hex * 2, "barcode": barcode, "image_filename": "other2.jpg"})
        check("create: same barcode -> 409", r.status_code == 409 and r.json().get("conflict") == "barcode", r.text)

        r = call("PATCH", f"/api/specimens/{spec_id}", json={"version": version, "species": "Acacia tortilis (Forssk.) Hayne", "status": "processed"})
        check("patch: save + move to 'processed' in one call", r.status_code == 200
              and r.json()["specimen"]["status"] == "processed" and r.json()["specimen"]["version"] == version + 1, r.text)
        new_version = r.json()["specimen"]["version"] if r.status_code == 200 else version

        printed = uuid.uuid4().hex[:20].upper()
        r = call("PATCH", f"/api/specimens/{spec_id}", json={"version": new_version, "barcode": printed.lower()})
        check("patch: barcode can be replaced (e.g. a printed barcode), stored in capitals",
              r.status_code == 200 and r.json()["specimen"]["barcode"] == printed, r.text)
        if r.status_code == 200:
            new_version = r.json()["specimen"]["version"]

        r = call("PATCH", f"/api/specimens/{spec_id}", json={"version": version, "species": "Stale write"})
        check("patch: old version -> 409 version_conflict", r.status_code == 409 and r.json().get("code") == "version_conflict", r.text)

        r = call("POST", f"/api/specimens/{spec_id}/status", json={"version": new_version, "status": "exported"})
        check("status: cannot jump to 'exported' by hand", r.status_code == 400, r.text)

        r = call("POST", f"/api/specimens/{spec_id}/status", json={"version": new_version, "status": "left_out"})
        check("status: 'left_out' without a note is refused", r.status_code == 400 and r.json().get("code") == "note_required", r.text)
        r = call("POST", f"/api/specimens/{spec_id}/status", json={"version": new_version, "status": "left_out", "note": "Label unreadable (smoke test)"})
        check("status: 'left_out' with a note works", r.status_code == 200 and r.json()["specimen"]["status_note"].startswith("Label"), r.text)
        v = r.json()["specimen"]["version"] if r.status_code == 200 else new_version

        r = call("GET", "/api/specimens?status=left_out&q=smoke")
        check("list: left-out tab finds it by status + search text",
              r.status_code == 200 and any(i["id"] == spec_id for i in r.json()["items"]), r.text)
        r = call("GET", "/api/specimens?status=processed,exported,in_brahms")
        check("list: it is NOT in the 'sent / ready' tabs now", all(i["id"] != spec_id for i in r.json()["items"]), r.text)
        r = call("GET", "/api/specimens/summary")
        check("summary: counts present", r.status_code == 200 and r.json()["counts"]["left_out"] >= 1, r.text)

        r = call("POST", f"/api/specimens/{spec_id}/status", json={"version": v, "status": "needs_review"})
        check("status: reopen left-out -> needs_review", r.status_code == 200 and r.json()["specimen"]["claim_active"] is True, r.text)

        r = call("GET", f"/api/specimens/{spec_id}/events")
        trail = [(e["from_status"], e["to_status"]) for e in r.json().get("events", [])]
        check("events: full audit trail recorded", trail == [(None, "processing"), ("processing", "processed"),
              ("processed", "left_out"), ("left_out", "needs_review")], trail)
    finally:
        if spec_id:
            r = call("DELETE", f"/api/specimens/{spec_id}")
            check("cleanup: test specimen deleted", r.status_code == 200, r.text)

    print("\nALL CHECKS PASSED" if failures == 0 else f"\n{failures} CHECK(S) FAILED")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())