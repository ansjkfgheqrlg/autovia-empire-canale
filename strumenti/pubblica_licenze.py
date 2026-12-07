#!/usr/bin/env python3
"""Pubblica lo stato delle licenze di Autovia Empire come FILE FIRMATO (costo zero, nessun server).

Il file «stato-licenze.json» va nel canale pubblico GitHub; l'app lo scarica a ogni apertura
(implementation/controllo_licenza.py, modo file). Qui dentro NON ci sono nomi ne' email: ogni concessionario e' uno
pseudonimo = SHA-256(sale + ":" + id)[:32]. Il sale sta nel file (serve all'app per ritrovare il proprio pseudonimo):
la protezione vera e' che l'id sia un CODICE CASUALE lungo (es. av-7k3m9x2qf8ab), non un nome. L'importazione avvisa
se un id e' corto o assomiglia a un nome.

Due file:
  stato/licenze-pseudonimo.json   INGRESSO, senza firma e senza dati personali (sta nel repo del canale; lo aggiorna
                                  il Worker Stripe o questo strumento). Per ogni pseudonimo: sospesa, valido_fino,
                                  tolleranza_fino, perpetua, moduli.
  stato-licenze.json              USCITA firmata: stato calcolato oggi + numero progressivo + scadenza del file.

Comandi:
  importa   --dati licenze/dati/licenze.json --stato stato/licenze-pseudonimo.json [--listino licenze/listino.json]
            porta nell'ingresso le licenze dell'archivio locale (aggiunge/aggiorna; non tocca le voci che non conosce)
  imposta   ID --stato ... (--sospesa | --riattiva | --tolleranza-fino AAAA-MM-GG | --valido-fino AAAA-MM-GG) --sale-da-file
  allinea   --dati licenze/dati/licenze.json --stato stato/licenze-pseudonimo.json
            porta nell'archivio locale (quello che mostra la pagina Prodotti di Areus) i cambi dei pagamenti Stripe
  firma     --stato ... --uscita stato-licenze.json [--chiave PEM | env AUTOVIA_CHIAVE_LICENZE (percorso)
            | env AUTOVIA_CHIAVE_LICENZE_PEM (testo, per i segreti di GitHub)] [--listino ...] [--validita-giorni 10]
  verifica  --file stato-licenze.json --pubblica chiave-pubblica-licenze.pub

La chiave privata non si stampa mai e non si scrive in nessun file.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

FORMATO = 1
VALIDITA_GIORNI = 10          # un file piu' vecchio non lo accetta nessuna app: la ripubblicazione giornaliera lo rinnova
MODULI_PREDEFINITI = ("contratti", "immagini", "preventivi")


def pseudonimo(ident: str, sale: str) -> str:
    return hashlib.sha256(f"{sale}:{ident}".encode("utf-8")).hexdigest()[:32]


def canonico(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":")).encode()


def stato_calcolato(voce: dict, oggi: dt.date) -> str:
    """Stessa regola di licenze/servizio_licenze.py (Archivio._calcola): una prova la tiene allineata."""
    if voce.get("perpetua"):
        return "sospesa" if voce.get("sospesa") else "attiva"
    if voce.get("sospesa"):
        return "sospesa"
    if voce.get("tolleranza_fino"):
        return "tolleranza" if oggi <= dt.date.fromisoformat(voce["tolleranza_fino"]) else "sospesa"
    if voce.get("valido_fino") and dt.date.fromisoformat(voce["valido_fino"]) < oggi:
        return "scaduta"
    return "attiva"


def moduli_validi(listino_path: Path | None) -> tuple[str, ...]:
    if listino_path and Path(listino_path).exists():
        return tuple(sorted(json.loads(Path(listino_path).read_text(encoding="utf-8"))["moduli"]))
    return MODULI_PREDEFINITI


def leggi_stato(percorso: Path) -> dict:
    if Path(percorso).exists():
        d = json.loads(Path(percorso).read_text(encoding="utf-8"))
        d.setdefault("licenze", {})
        return d
    return {"formato": FORMATO, "sale": secrets.token_hex(16), "licenze": {}}


def scrivi_json(percorso: Path, d: dict) -> None:
    percorso = Path(percorso)
    percorso.parent.mkdir(parents=True, exist_ok=True)
    tmp = percorso.with_suffix(percorso.suffix + ".tmp")
    tmp.write_text(json.dumps(d, indent=2, sort_keys=True, ensure_ascii=True) + "\n", encoding="utf-8")
    os.replace(tmp, percorso)


def id_debole(ident: str) -> bool:
    """Un id corto o solo lettere assomiglia a un nome: l'hash si puo' indovinare provando nomi."""
    return len(ident) < 12 or ident.isalpha()


def importa(dati: Path, stato_path: Path, listino: Path | None = None) -> tuple[dict, list[str]]:
    validi = moduli_validi(listino)
    arch = json.loads(Path(dati).read_text(encoding="utf-8"))["licenze"]
    st = leggi_stato(stato_path)
    avvisi = []
    for ident, lic in sorted(arch.items()):
        moduli = sorted(set(lic.get("moduli") or MODULI_PREDEFINITI))
        ignoti = [m for m in moduli if m not in validi]
        if ignoti:
            raise ValueError(f"licenza {pseudonimo(ident, st['sale'])[:8]}: modulo sconosciuto {ignoti}")
        st["licenze"][pseudonimo(ident, st["sale"])] = {
            "sospesa": bool(lic.get("sospesa")), "valido_fino": lic.get("valido_fino"),
            "tolleranza_fino": lic.get("tolleranza_fino"), "perpetua": bool(lic.get("perpetua")), "moduli": moduli}
        if id_debole(ident):
            avvisi.append(f"id debole (assomiglia a un nome): {ident[:3]}... usare un codice casuale lungo")
    scrivi_json(stato_path, st)
    return st, avvisi


def allinea(dati: Path, stato_path: Path, adesso: dt.datetime | None = None) -> list[str]:
    """Verso Areus: porta nell'archivio LOCALE (quello che legge la pagina Prodotti, con i nomi) i cambi che il Worker
    Stripe ha scritto nell'ingresso del canale. Si abbinano per pseudonimo; ogni cambio entra nel registro locale."""
    adesso = adesso or dt.datetime.now(dt.timezone.utc)
    st = leggi_stato(stato_path)
    d = json.loads(Path(dati).read_text(encoding="utf-8"))
    d.setdefault("registro", [])
    cambi = []
    for ident, lic in d["licenze"].items():
        v = st["licenze"].get(pseudonimo(ident, st["sale"]))
        if not v:
            continue
        nuovo = {k: v.get(k) for k in ("sospesa", "valido_fino", "tolleranza_fino", "perpetua")}
        nuovo["sospesa"] = bool(nuovo["sospesa"])
        if v.get("moduli"):
            nuovo["moduli"] = sorted(v["moduli"])
        if any(lic.get(k) != x for k, x in nuovo.items()):
            prima = stato_calcolato(lic, adesso.date())
            lic.update(nuovo)
            lic["modificata"] = adesso.isoformat(timespec="seconds")
            d["registro"].append({"quando": lic["modificata"], "id": ident, "azione": "allinea", "da": prima,
                                  "a": stato_calcolato(lic, adesso.date()), "motivo": "dal canale (pagamenti Stripe)", "chi": "pubblica_licenze"})
            cambi.append(f"{pseudonimo(ident, st['sale'])[:8]}: {prima} -> {stato_calcolato(lic, adesso.date())}")
    if cambi:
        scrivi_json(dati, d)
    return cambi


def imposta(ident: str, stato_path: Path, **campi) -> dict:
    st = leggi_stato(stato_path)
    p = pseudonimo(ident, st["sale"])
    if p not in st["licenze"]:
        raise KeyError("licenza sconosciuta")
    if st["licenze"][p].get("perpetua") and campi.get("tolleranza_fino"):
        raise ValueError("licenza perpetua: nessun controllo dei pagamenti")
    st["licenze"][p].update({k: v for k, v in campi.items() if v is not None})
    scrivi_json(stato_path, st)
    return st["licenze"][p]


def carica_chiave(percorso: str | None = None):
    from cryptography.hazmat.primitives import serialization
    pem = None
    if percorso:
        pem = Path(percorso).read_bytes()
    elif os.environ.get("AUTOVIA_CHIAVE_LICENZE_PEM"):
        testo = os.environ["AUTOVIA_CHIAVE_LICENZE_PEM"].strip()
        if not testo.startswith("-----"):          # base64 su una riga (come lo scrive PREPARA-CANALE-LICENZE)
            import base64
            testo = base64.b64decode(testo).decode("ascii")
        pem = testo.replace("\\n", "\n").encode()
    elif os.environ.get("AUTOVIA_CHIAVE_LICENZE"):
        pem = Path(os.environ["AUTOVIA_CHIAVE_LICENZE"]).read_bytes()
    if not pem:
        raise ValueError("manca la chiave di firma (--chiave, AUTOVIA_CHIAVE_LICENZE o AUTOVIA_CHIAVE_LICENZE_PEM)")
    return serialization.load_pem_private_key(pem, password=None)


def costruisci(stato_in: dict, adesso: dt.datetime, seq_precedente: int = 0, listino: Path | None = None,
               validita_giorni: int = VALIDITA_GIORNI) -> dict:
    """File da firmare. Il numero progressivo = max(secondi dall'epoca, precedente+1): cresce sempre, senza stato da custodire."""
    validi = moduli_validi(listino)
    oggi = adesso.date()
    voci = {}
    for p, v in sorted(stato_in["licenze"].items()):
        moduli = sorted(set(v.get("moduli") or []))
        if not moduli or any(m not in validi for m in moduli):
            raise ValueError(f"voce {p[:8]}: moduli non validi")
        voci[p] = {"stato": stato_calcolato(v, oggi), "perpetua": bool(v.get("perpetua")), "moduli": moduli,
                   "valido_fino": v.get("valido_fino"), "tolleranza_fino": v.get("tolleranza_fino")}
    return {"formato": FORMATO, "seq": max(int(adesso.timestamp()), int(seq_precedente) + 1),
            "emesso": adesso.isoformat(timespec="seconds"),
            "valido_fino": (adesso + dt.timedelta(days=validita_giorni)).isoformat(timespec="seconds"),
            "sale": stato_in["sale"], "licenze": voci}


def guardia(precedente: dict | None, nuovo: dict, consenti_perpetue: bool = False) -> None:
    """Controllo di buon senso prima di firmare (difesa se il token del Worker venisse abusato): nessuna licenza sparisce
    di colpo e una licenza PERPETUA (Novacar) non si ferma da qui senza un consenso esplicito di Max."""
    if not precedente:
        return
    prima, dopo = precedente.get("licenze", {}), nuovo["licenze"]
    spariti = [p[:8] for p in prima if p not in dopo]
    if spariti:
        raise ValueError(f"guardia: licenze sparite dal file ({', '.join(spariti)}): ripubblicazione fermata")
    if not consenti_perpetue:
        toccate = [p[:8] for p, v in prima.items() if v.get("perpetua") and (not dopo[p].get("perpetua") or dopo[p]["stato"] != "attiva")]
        if toccate:
            raise ValueError(f"guardia: licenza perpetua cambiata ({', '.join(toccate)}): serve il consenso esplicito (--consenti-perpetue)")


def firma_file(corpo: dict, chiave) -> dict:
    return {**corpo, "firma": base64.b64encode(chiave.sign(canonico(corpo))).decode()}


def pubblica(stato_path: Path, uscita: Path, chiave, adesso: dt.datetime | None = None, listino: Path | None = None,
             validita_giorni: int = VALIDITA_GIORNI, con_guardia: bool = False, consenti_perpetue: bool = False) -> dict:
    adesso = adesso or dt.datetime.now(dt.timezone.utc)
    prec, vecchio = 0, None
    if Path(uscita).exists():
        try:
            vecchio = json.loads(Path(uscita).read_text(encoding="utf-8"))
            prec = int(vecchio.get("seq") or 0)
        except Exception:
            prec, vecchio = 0, None
    corpo = costruisci(leggi_stato(stato_path), adesso, prec, listino, validita_giorni)
    if con_guardia:
        guardia(vecchio, corpo, consenti_perpetue)
    f = firma_file(corpo, chiave)
    scrivi_json(uscita, f)
    return f


def verifica(percorso: Path, pubblica_pem: bytes) -> tuple[bool, str]:
    from cryptography.hazmat.primitives import serialization
    r = json.loads(Path(percorso).read_text(encoding="utf-8"))
    firma = r.pop("firma", None)
    if not firma:
        return False, "senza firma"
    try:
        serialization.load_pem_public_key(pubblica_pem).verify(base64.b64decode(firma), canonico(r))
    except Exception:
        return False, "firma non valida"
    return True, f"ok (seq {r.get('seq')}, {len(r.get('licenze', {}))} licenze, valido fino al {r.get('valido_fino')})"


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("importa"); a.add_argument("--dati", required=True); a.add_argument("--stato", required=True); a.add_argument("--listino")
    b = sub.add_parser("imposta"); b.add_argument("id"); b.add_argument("--stato", required=True)
    g = b.add_mutually_exclusive_group(required=True)
    g.add_argument("--sospesa", action="store_true"); g.add_argument("--riattiva", action="store_true")
    g.add_argument("--tolleranza-fino"); g.add_argument("--valido-fino")
    e = sub.add_parser("allinea"); e.add_argument("--dati", required=True); e.add_argument("--stato", required=True)
    c = sub.add_parser("firma"); c.add_argument("--stato", required=True); c.add_argument("--uscita", required=True)
    c.add_argument("--chiave"); c.add_argument("--listino"); c.add_argument("--validita-giorni", type=int, default=VALIDITA_GIORNI)
    c.add_argument("--guardia", action="store_true", help="rifiuta se spariscono licenze o cambia una perpetua")
    c.add_argument("--consenti-perpetue", action="store_true", help="consenso esplicito di Max a toccare una licenza perpetua")
    d = sub.add_parser("verifica"); d.add_argument("--file", required=True); d.add_argument("--pubblica", required=True)
    x = ap.parse_args(argv)
    try:
        if x.cmd == "importa":
            st, avvisi = importa(Path(x.dati), Path(x.stato), Path(x.listino) if x.listino else None)
            print(f"importate {len(st['licenze'])} licenze (pseudonimi) in {x.stato}")
            for t in avvisi:
                print("ATTENZIONE:", t)
        elif x.cmd == "allinea":
            cambi = allinea(Path(x.dati), Path(x.stato))
            print(f"allineate {len(cambi)} licenze")
            for c in cambi:
                print("  " + c)
        elif x.cmd == "imposta":
            campi = ({"sospesa": True} if x.sospesa else {"sospesa": False, "tolleranza_fino": None} if x.riattiva
                     else {"tolleranza_fino": x.tolleranza_fino} if x.tolleranza_fino else {"valido_fino": x.valido_fino})
            if x.riattiva:   # None non si scrive: la tolleranza si toglie esplicitamente
                st = leggi_stato(Path(x.stato)); p = pseudonimo(x.id, st["sale"])
                if p in st["licenze"]:
                    st["licenze"][p]["tolleranza_fino"] = None
                    scrivi_json(Path(x.stato), st)
            imposta(x.id, Path(x.stato), **campi)
            print("fatto")
        elif x.cmd == "firma":
            f = pubblica(Path(x.stato), Path(x.uscita), carica_chiave(x.chiave), listino=Path(x.listino) if x.listino else None,
                         validita_giorni=x.validita_giorni, con_guardia=x.guardia, consenti_perpetue=x.consenti_perpetue)
            print(f"pubblicato {x.uscita}: seq {f['seq']}, {len(f['licenze'])} licenze, valido fino al {f['valido_fino']}")
        elif x.cmd == "verifica":
            ok, msg = verifica(Path(x.file), Path(x.pubblica).read_bytes())
            print(("OK " if ok else "NO ") + msg)
            return 0 if ok else 1
    except (KeyError, ValueError, FileNotFoundError) as e:
        print(f"ERRORE: {e}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
