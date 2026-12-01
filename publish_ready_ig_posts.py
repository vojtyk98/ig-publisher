"""
Publikuje na Instagram příspěvky, kterým nastal čas.

Fronta je v repozitáři scheduler-folder/NotPlaned: ke každému obrázku patří JSON
{"filename": "...", "publish_time": <unix čas>, "caption": "..."}.
Po úspěšné publikaci se obrázek i JSON smažou.
"""

import base64
import json
import os
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests

# ========== Nastavení ==========

ACCESS_TOKEN = os.getenv("ACCESS_TOKEN")
GH_TOKEN = os.getenv("GH_TOKEN")
INSTAGRAM_ID = "17841472710123488"

GITHUB_USERNAME = "vojtyk98"
GITHUB_REPOSITORY = "scheduler-folder"
GITHUB_BRANCH = "main"
GITHUB_UPLOAD_FOLDER = "NotPlaned"

GRAPH = "https://graph.facebook.com/v24.0"
API_BASE = f"https://api.github.com/repos/{GITHUB_USERNAME}/{GITHUB_REPOSITORY}/contents/{GITHUB_UPLOAD_FOLDER}"
RAW_BASE = f"https://raw.githubusercontent.com/{GITHUB_USERNAME}/{GITHUB_REPOSITORY}/{GITHUB_BRANCH}/{GITHUB_UPLOAD_FOLDER}/"

EARLY = 120              # max. 2 minuty předem
LATE_LIMIT = 6 * 3600    # když se Action zpozdí, publikuj ještě do 6 hodin
TIMEOUT = 30             # s, časový limit každého dotazu

gh = requests.Session()
gh.headers.update({"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"})


# ========== GitHub ==========

def list_jsons():
    resp = gh.get(API_BASE, params={"ref": GITHUB_BRANCH}, timeout=TIMEOUT)
    print(f"[📦] Načítám frontu: {resp.status_code}")
    if resp.status_code != 200:
        print(f"[❌] Nelze načíst obsah složky: {resp.text[:200]}")
        return []
    return [f for f in resp.json() if f["name"].endswith(".json")]


def read_json(name):
    resp = gh.get(f"{API_BASE}/{quote(name)}", params={"ref": GITHUB_BRANCH}, timeout=TIMEOUT)
    if resp.status_code != 200:
        return None, None
    body = resp.json()
    return json.loads(base64.b64decode(body["content"]).decode("utf-8")), body["sha"]


def delete(filename):
    url = f"{API_BASE}/{quote(filename)}"
    get_resp = gh.get(url, params={"ref": GITHUB_BRANCH}, timeout=TIMEOUT)
    if get_resp.status_code != 200:
        print(f"[⚠️] {filename} nenalezen.")
        return False
    resp = gh.delete(url, json={"message": f"Delete {filename}", "sha": get_resp.json()["sha"],
                                "branch": GITHUB_BRANCH}, timeout=TIMEOUT)
    ok = resp.status_code in (200, 201)
    print(f"[{'✅' if ok else '❌'}] Mazání {filename}: {resp.status_code}")
    return ok


def rename(name, suffix, reason):
    """Přejmenuje JSON (např. na .error.json), aby se už znovu nezpracovával."""
    url = f"{API_BASE}/{quote(name)}"
    get_resp = gh.get(url, params={"ref": GITHUB_BRANCH}, timeout=TIMEOUT)
    if get_resp.status_code != 200:
        print(f"[⚠️] Nelze načíst {name} pro přejmenování.")
        return
    new_name = name.replace(".json", f".{suffix}.json")
    put = gh.put(f"{API_BASE}/{quote(new_name)}", json={
        "message": f"{name} → {new_name} ({reason})",
        "content": get_resp.json()["content"].replace("\n", ""),
        "branch": GITHUB_BRANCH,
    }, timeout=TIMEOUT)
    if put.status_code in (200, 201):
        print(f"[🚧] {name} přejmenován na {new_name} ({reason}).")
        delete(name)
    else:
        print(f"[❌] Přejmenování selhalo: {put.text[:200]}")


# ========== Instagram ==========

def publish_to_ig(image_url, caption):
    print(f"➡️ Posílám na IG: {image_url}")
    r = requests.post(f"{GRAPH}/{INSTAGRAM_ID}/media",
                      data={"image_url": image_url, "caption": caption, "access_token": ACCESS_TOKEN},
                      timeout=TIMEOUT)
    container = r.json()
    print(f"🔎 Kontejner: {r.status_code} — {container}")
    c_id = container.get("id")
    if not c_id:
        return None

    # počkat, až Instagram obrázek zpracuje (max. ~2 minuty)
    for _ in range(24):
        st = requests.get(f"{GRAPH}/{c_id}", params={"fields": "status_code", "access_token": ACCESS_TOKEN},
                          timeout=TIMEOUT).json().get("status_code")
        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            print(f"[❌] Instagram obrázek odmítl: {st}")
            return None
        time.sleep(5)
    else:
        print("[⚠️] Instagram obrázek nezpracoval včas, zkusím to při dalším běhu.")
        return None

    r2 = requests.post(f"{GRAPH}/{INSTAGRAM_ID}/media_publish",
                       data={"creation_id": c_id, "access_token": ACCESS_TOKEN}, timeout=TIMEOUT)
    publish = r2.json()
    print(f"🔎 Publikace: {r2.status_code} — {publish}")
    return publish.get("id")


# ========== Hlavní běh ==========

def main():
    if not ACCESS_TOKEN or not GH_TOKEN:
        sys.exit("[❌] Chybí ACCESS_TOKEN nebo GH_TOKEN.")
    print("🔄 Načítám naplánované příspěvky...")
    now = int(datetime.now(timezone.utc).timestamp())

    for f in list_jsons():
        name = f["name"]
        if ".error." in name or ".expired." in name:
            continue
        print(f"\n🔍 {name}")

        data, _ = read_json(name)
        if not data or not data.get("filename") or not data.get("publish_time"):
            print("[⚠️] JSON nejde načíst nebo je chybně vyplněný.")
            continue
        publish_time = int(data["publish_time"])

        if now < publish_time - EARLY:
            print(f"⏳ Ještě není čas (zbývá {(publish_time - now) // 60} min).")
            continue
        if now > publish_time + LATE_LIMIT:
            print(f"⌛ Prošvihnuto o víc než {LATE_LIMIT // 3600} h, nepublikuji.")
            rename(name, "expired", "prošvihnutý čas")
            continue

        post_id = publish_to_ig(RAW_BASE + quote(data["filename"]), data.get("caption") or "#MrJoke")
        if not post_id:
            print("[⛔] Publikace se nezdařila, zkusím při dalším běhu.")
            continue

        print(f"🎉 Publikováno! Post ID: {post_id}")
        ok_json = delete(name)          # nejdřív JSON, aby se příspěvek nikdy nepublikoval dvakrát
        ok_img = delete(data["filename"])
        if not ok_json:
            rename(name, "error", "publikováno, ale JSON nejde smazat")
        elif not ok_img:
            print("[⚠️] Obrázek se nepodařilo smazat, ale příspěvek už se znovu nepublikuje.")


if __name__ == "__main__":
    main()
