#!/usr/bin/env python3
"""Veille appels d'offre : location de boxes / self-stockage / garde-meubles / archives.
Sources : BOAMP (OpenDataSoft, mots-cles + CPV), TED (API v3, mots-cles + CPV),
flux RSS optionnels (sources_rss.txt). Ecrit docs/data.json pour le site."""

import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

MOTS_CLES = [
    # stockage / box
    "location de box", "location de boxes", "location d'un box", "location de box de stockage",
    "box de stockage", "boxes de stockage", "box sécurisé", "box securise",
    "self-stockage", "self stockage", "selfstockage", "self-storage", "self storage",
    "garde-meuble", "garde meuble", "garde-meubles", "garde meubles", "gardemeuble",
    "stockage de mobilier", "stockage de matériel", "stockage de materiel",
    "location d'espace de stockage", "location d'espaces de stockage",
    "location de local de stockage", "location de locaux de stockage",
    "location de surface de stockage", "mise à disposition de locaux de stockage",
    "mise a disposition de locaux de stockage", "espace de stockage",
    "entrepôt de stockage", "location d'entrepôt", "location de garde-meuble",
    "conteneur de stockage", "location de conteneurs", "container de stockage",
    "stockage temporaire", "stockage de biens", "stockage de véhicules",
    # archives
    "archivage externalisé", "archivage externalise", "stockage d'archives",
    "externalisation des archives", "conservation d'archives", "gestion des archives",
    "stockage de documents", "archivage physique", "tiers archivage",
    # demenagement / mobilier
    "déménagement et garde-meuble", "demenagement et garde meuble",
    "stockage de mobilier urbain", "stockage des archives",
]
CPV = [
    "63121000",  # stockage et entreposage
    "63121100",  # stockage
    "63120000",  # services d'entreposage
    "70310000",  # location de bâtiments
    "70220000",  # location de biens non résidentiels
    "70300000",  # location de biens immobiliers
    "79995100",  # archivage
    "79995000",  # gestion de bibliothèques/archives
    "98341000",  # services de logement
    "60100000",  # transport (demenagement)
    "98392000",  # services de déménagement
]
EXCLUSIONS = ["box internet", "box adsl", "box fibre", "box tv", "box opérateur",
              "box operateur", "box 4g", "box wifi"]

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
    clauses = " OR ".join('search("%s")' % m for m in MOTS_CLES)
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


def _ted_requete(query):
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


def chercher_ted():
    depuis = (date.today() - timedelta(days=JOURS)).strftime("%Y%m%d")
    base = "organisation-country-buyer=FRA AND publication-date>=%s" % depuis
    q_cpv = base + " AND classification-cpv IN (%s)" % " ".join(CPV)
    return _ted_requete(q_cpv)


def chercher_rss():
    """Flux RSS optionnels : une URL par ligne dans sources_rss.txt."""
    if not RSS_FILE.exists():
        return []
    out = []
    for ligne in RSS_FILE.read_text(encoding="utf-8").splitlines():
        url = ligne.strip()
        if not url or url.startswith("#"):
            continue
        r = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": "veille-ao-box"})
        r.raise_for_status()
        racine = ET.fromstring(r.content)
        for item in racine.iter("item"):
            titre = (item.findtext("title") or "").strip()
            desc = re.sub("<[^>]+>", " ", item.findtext("description") or "")
            if not pertinent(titre + " " + desc):
                continue
            lien = (item.findtext("link") or "").strip()
            out.append({
                "id": "RSS-" + (item.findtext("guid") or lien),
                "source": "RSS", "titre": titre, "acheteur": "",
                "date_pub": date.today().isoformat(), "date_limite": "",
                "departement": "", "url": lien,
            })
    return out


def main():
    avis, erreurs = [], []
    for nom, fn in (("BOAMP", chercher_boamp), ("TED", chercher_ted), ("RSS", chercher_rss)):
        try:
            avis += fn()
        except Exception as e:
            erreurs.append("%s : %s" % (nom, e))
            print("[WARN] %s : %s" % (nom, e))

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
