#!/usr/bin/env python3
"""Veille appels d'offre : location de boxes / self-stockage / garde-meubles / archives.
Sources : BOAMP (OpenDataSoft), TED (API v3), flux RSS optionnels (sources_rss.txt).
Ecrit docs/data.json pour le site."""

import json
import os
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

MOTS_CLES = [
    # box / self-stockage
    "location de box", "location de boxes", "box de stockage", "boxes de stockage",
    "self-stockage", "self stockage", "self-storage", "self storage",
    "box sécurisé", "box securise", "location d'espace de stockage",
    "location de local de stockage", "location de locaux de stockage",
    "location d'entrepôt", "location d'entrepot", "location de conteneur",
    "conteneur de stockage", "stockage temporaire", "stockage de mobilier",
    "stockage de véhicules", "stockage de materiel", "stockage de matériel",
    "mise à disposition de locaux de stockage",
    # garde-meubles
    "garde-meuble", "garde meuble", "garde-meubles", "gardemeuble",
    "déménagement et garde", "demenagement et garde",
    # archives
    "archivage externalisé", "archivage externalise", "tiers archivage",
    "externalisation des archives", "conservation d'archives",
    "stockage d'archives", "stockage de documents", "archivage physique",
    "gestion externalisée des archives",
]
CPV = ["63121000", "63121100", "63120000", "70310000", "70220000", "70200000",
       "79995100", "79995000", "98341000", "60100000", "98392000"]
EXCLUSIONS = ["box internet", "box adsl", "box fibre", "box tv", "box opérateur",
              "box 4g", "box wifi"]

JOURS = int(os.getenv("JOURS_HISTORIQUE", "30"))
DATA_FILE = Path("docs/data.json")
RSS_FILE = Path("sources_rss.txt")
TIMEOUT = 30

BOAMP_URL = ("https://boamp-datadila.opendatasoft.com/api/explore/v2.1/"
             "catalog/datasets/boamp/records")
TED_URL = "https://api.ted.europa.eu/v3/notices/search"


def pertinent(texte):
    t = (texte or "").lower()
    if any(x in t for x in EXCLUSIONS):
        return False
    return any(m in t for m in MOTS_CLES)


def chercher_boamp():
    depuis = (date.today() - timedelta(days=JOURS)).isoformat()
    clauses = " OR ".join('search("%s")' % m.replace('"', "") for m in MOTS_CLES)
    where = "dateparution >= date'%s' AND (%s)" % (depuis, clauses)
    resultats, offset = [], 0
    while offset < 1000:
        r = requests.get(BOAMP_URL, params={
            "where": where, "limit": 100, "offset": offset,
            "order_by": "dateparution desc"}, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        for rec in data.get("results", []):
            objet = rec.get("objet") or ""
            if not pertinent(objet):
                continue
            dep = rec.get("code_departement") or []
            if isinstance(dep, str):
                dep = [dep]
            resultats.append({
                "id": "BOAMP-" + str(rec.get("idweb")),
                "source": "BOAMP",
                "titre": objet,
                "acheteur": rec.get("nomacheteur", "") or "",
                "date_pub": str(rec.get("dateparution", "") or "")[:10],
                "date_limite": str(rec.get("datelimitereponse", "") or "")[:10],
                "departement": ", ".join(dep),
                "url": rec.get("url_avis", "") or "",
            })
        offset += 100
        if offset >= data.get("total_count", 0):
            break
    return resultats


def _texte(v):
    if isinstance(v, dict):
        return v.get("fra") or next(iter(v.values()), "")
    if isinstance(v, list):
        return " ".join(_texte(x) for x in v)
    return str(v or "")


def chercher_ted():
    depuis = (date.today() - timedelta(days=JOURS)).strftime("%Y%m%d")
    query = ("organisation-country-buyer=FRA AND publication-date>=%s "
             "AND classification-cpv IN (%s)" % (depuis, " ".join(CPV)))
    out, page = [], 1
    while page <= 5:
        body = {"query": query,
                "fields": ["notice-title", "buyer-name", "publication-date",
                           "deadline-receipt-tender-date-lot", "publication-number"],
                "limit": 100, "page": page, "scope": "ACTIVE"}
        r = requests.post(TED_URL, json=body, timeout=TIMEOUT)
        r.raise_for_status()
        notices = r.json().get("notices", [])
        for n in notices:
            titre = _texte(n.get("notice-title"))
            if not pertinent(titre):
                continue
            num = n.get("publication-number", "")
            out.append({
                "id": "TED-" + num, "source": "TED", "titre": titre,
                "acheteur": _texte(n.get("buyer-name")),
                "date_pub": str(n.get("publication-date", ""))[:10],
                "date_limite": _texte(n.get("deadline-receipt-tender-date-lot"))[:10],
                "departement": "",
                "url": "https://ted.europa.eu/fr/notice/-/detail/%s" % num,
            })
        if len(notices) < 100:
            break
        page += 1
    return out


def chercher_rss():
    """Lit les flux RSS listes dans sources_rss.txt (un par ligne)."""
    if not RSS_FILE.exists():
        return []
    out = []
    for ligne in RSS_FILE.read_text(encoding="utf-8").splitlines():
        url = ligne.strip()
        if not url or url.startswith("#"):
            continue
        r = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": "veille-ao"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for it in root.iter("item"):
            titre = (it.findtext("title") or "").strip()
            desc = (it.findtext("description") or "")
            if not pertinent(titre + " " + desc):
                continue
            lien = (it.findtext("link") or "").strip()
            try:
                d = parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
            except Exception:
                d = date.today().isoformat()
            out.append({"id": "RSS-" + (lien or titre), "source": "RSS",
                        "titre": titre, "acheteur": "", "date_pub": d,
                        "date_limite": "", "departement": "", "url": lien})
    return out


def main():
    avis, erreurs = [], []
    for nom, fn in (("BOAMP", chercher_boamp), ("TED", chercher_ted),
                    ("RSS", chercher_rss)):
        try:
            avis += fn()
        except Exception as e:
            erreurs.append("%s : %s" % (nom, e))
            print("[WARN] %s : %s" % (nom, e))

    # Fusion avec l'historique existant (on garde les anciens avis)
    anciens = {}
    if DATA_FILE.exists():
        try:
            for a in json.loads(DATA_FILE.read_text(encoding="utf-8")).get("avis", []):
                anciens[a["id"]] = a
        except Exception:
            pass
    for a in avis:
        anciens[a["id"]] = a
    tous = sorted(anciens.values(), key=lambda a: a.get("date_pub", ""), reverse=True)

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps({
        "maj": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "erreurs": erreurs,
        "avis": tous,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("%d avis trouvés, %d au total" % (len(avis), len(tous)))


if __name__ == "__main__":
    main()
