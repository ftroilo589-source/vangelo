"""Scarica la liturgia da chiesacattolica.it (solo letture, niente preghiere del messale).

V2 (retrocompatibile con V1):
- vangelo.json: oggi + i prossimi 14 giorni, aggiornato ogni notte
- anno_AAAA.json: tutto l'anno corrente (e dal 15 dicembre anche l'anno successivo)
- Supporta più messe nello stesso giorno (campo opzionale "messe") per Vigilie, Natale,
  Giovedì Santo e Defunti, mantenendo i campi top-level per la messa principale.
"""
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SCHEMA_VERSION = 2
URL = "https://www.chiesacattolica.it/liturgia-del-giorno/?data-liturgia={d}"
ROMA = ZoneInfo("Europe/Rome")
PAUSA = 0.4
GIORNI_PROSSIMI = 14

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 (uso personale)"})

SEZIONI = {
    "antifona d ingresso": "Antifona d'ingresso",
    "antifona di ingresso": "Antifona d'ingresso",
    "antifona ingresso": "Antifona d'ingresso",
    "colletta": "Colletta",
    "prima lettura": "Prima lettura",
    "salmo responsoriale": "Salmo responsoriale",
    "seconda lettura": "Seconda lettura",
    "canto al vangelo": "Canto al Vangelo",
    "acclamazione al vangelo": "Canto al Vangelo",
    "vangelo": "Vangelo",
    "sulle offerte": "Sulle offerte",
    "antifona alla comunione": "Antifona alla comunione",
    "antifona di comunione": "Antifona alla comunione",
    "dopo la comunione": "Dopo la comunione",
    "preghiera dopo la comunione": "Dopo la comunione",
}
INIZIO = {"Antifona d'ingresso", "Colletta", "Prima lettura", "Salmo responsoriale"}
INIZIO_NUOVA_MESSA = {"Antifona d'ingresso", "Colletta", "Prima lettura"}
LETTURE = ["Prima lettura", "Salmo responsoriale", "Seconda lettura", "Canto al Vangelo", "Vangelo"]

PREFISSI_FONTE = ("dal ", "dalla ", "dall'", "dall’", "dagli ", "dalle ", "dai ")
PREFISSI_SALMO = ("dal salmo", "dal cantico")

LIBRI_BIBBIA = (
    "Gen|Es|Lv|Nm|Dt|Gs|Gdc|Rt|Sam|Re|Cr|Esd|Ne|Tb|Gdt|Est|Mac|Gb|Sal|Pr|Qo|Ct|"
    "Sap|Sir|Is|Ger|Lam|Bar|Ez|Dn|Os|Gl|Am|Abd|Gio|Gn|Mi|Na|Ab|Sof|Ag|Zc|Ml|"
    "Mt|Mc|Lc|Gv|At|Rm|Cor|Gal|Ef|Fil|Col|Ts|Tm|Tt|Fm|Eb|Gc|Pt|Gd|Ap"
)
RIF_BIBLICO_RE = re.compile(
    rf"^(?:[1-3]\s?)?(?:{LIBRI_BIBBIA})\s*\d[\d,\.\-–;a-zA-Z\s\(\)]*$"
)

SOLENNITA_NOTE = (
    "natale del signore",
    "madre di dio",
    "epifania del signore",
    "san giuseppe",
    "annunciazione del signore",
    "pasqua di risurrezione",
    "risurrezione del signore",
    "ascensione del signore",
    "pentecoste",
    "santissima trinit",
    "corpo e sangue di cristo",
    "sacratissimo cuore di ges",
    "nativit di san giovanni battista",
    "santi pietro e paolo",
    "assunzione della beata vergine",
    "tutti i santi",
    "cristo re dell universo",
    "immacolata concezione",
)


def norm(riga):
    r = re.sub(r"[^\w\s]", " ", riga.lower())
    return re.sub(r"\s+", " ", r).strip()


def scarica(giorno):
    url = URL.format(d=giorno.strftime("%Y%m%d"))
    ultimo_err = None
    for tentativo in range(3):
        try:
            r = SESSION.get(url, timeout=30)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            ultimo_err = e
            time.sleep(1.5 * (tentativo + 1))
    raise ultimo_err


def righe_da_html(html):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        t.decompose()
    testo = soup.get_text("\n")
    righe = [re.sub(r"\s+", " ", r).strip() for r in testo.split("\n")]
    return [r for r in righe if r]


def estrai_messe(righe):
    """Divide la pagina in uno o più blocchi-messa completi."""
    marcatori = [(i, SEZIONI[norm(r)]) for i, r in enumerate(righe) if norm(r) in SEZIONI]
    start = next((k for k, (_, nome) in enumerate(marcatori) if nome in INIZIO), None)
    if start is None:
        return []
    marcatori = marcatori[start:]

    blocchi = []
    corrente = []
    ha_vangelo = False
    intestazione = righe[max(0, marcatori[0][0] - 8) : marcatori[0][0]]

    for k, (i, nome) in enumerate(marcatori):
        fine = marcatori[k + 1][0] if k + 1 < len(marcatori) else len(righe)
        corpo = righe[i + 1 : fine]

        # Una nuova messa inizia solo dopo aver già raccolto il Vangelo della precedente
        if ha_vangelo and nome in INIZIO_NUOVA_MESSA:
            blocchi.append((intestazione, corrente))
            prev_idx = marcatori[k - 1][0]
            intestazione = righe[max(prev_idx + 1, i - 8) : i]
            corrente = []
            ha_vangelo = False

        if corpo:
            corrente.append((nome, corpo))
            if nome == "Vangelo":
                ha_vangelo = True

    if corrente:
        blocchi.append((intestazione, corrente))
    return blocchi


def taglia(corpo):
    """Ferma il testo appena inizia la parte successiva (altra messa, forma breve, formula finale)."""
    out = []
    for r in corpo:
        rn = norm(r)
        if (
            r.upper().startswith("COMMEMORAZIONE")
            or rn in {"forma breve", "oppure", "lettura breve", "forma piu breve"}
            or rn.startswith(("colore liturgico", "conferenza episcopale"))
            or r.startswith((
                "Parola del Signore",
                "Parola di Dio",
                "Si dice il Credo",
                "Lode a te, o Cristo",
                "Rendiamo grazie a Dio",
            ))
        ):
            break
        out.append(r)
    return out


def e_riferimento(riga):
    return len(riga) <= 45 and bool(RIF_BIBLICO_RE.match(riga))


def estrai_riferimento(corpo):
    for r in corpo[:8]:
        if e_riferimento(r):
            return r.strip()
    return ""


def fonte_e_testo(corpo, nome_sezione):
    corpo = taglia(corpo)
    rif = estrai_riferimento(corpo)
    fonte = ""

    if nome_sezione == "Salmo responsoriale":
        for i, r in enumerate(corpo[:4]):
            if r.lower().startswith(PREFISSI_SALMO):
                fonte = r
                corpo = corpo[i + 1 :]
                break
    elif nome_sezione in ("Prima lettura", "Seconda lettura", "Vangelo"):
        for i, r in enumerate(corpo[:6]):
            if r.lower().startswith(PREFISSI_FONTE):
                fonte = r
                corpo = corpo[i + 1 :]
                break

    testo = []
    for r in corpo:
        if r in {".", "(", ")"} or e_riferimento(r):
            continue
        testo.append(r)
    return fonte, rif, "\n".join(testo).strip()


def normalizza_colore(raw):
    c = norm(raw)
    for chiave, valore in [
        ("rosaceo", "rosaceo"),
        ("rosa", "rosaceo"),
        ("bianco", "bianco"),
        ("rosso", "rosso"),
        ("verde", "verde"),
        ("viola", "viola"),
        ("nero", "nero"),
    ]:
        if chiave in c:
            return valore
    return c


def celebrazione_colore_tipo(giorno, righe):
    nome_pulito, colore, contesto_tipo = "", "", ""
    for i, r in enumerate(righe):
        if norm(r) == "colore liturgico" and i >= 1 and i + 1 < len(righe):
            raw_titolo = righe[i - 1]
            prima = righe[i - 2] if i >= 2 else ""
            nome_pulito = re.sub(r"\(.*?\)", "", raw_titolo).strip()
            colore = normalizza_colore(righe[i + 1])
            contesto_tipo = f"{prima} {raw_titolo}".lower()
            break

    n = norm(contesto_tipo)
    if "solennit" in n or any(s in n for s in SOLENNITA_NOTE):
        grado = "Solennità"
    elif "domenica" in n or giorno.weekday() == 6:
        grado = "Domenica"
    elif "festa" in n:
        grado = "Festa"
    elif "memoria" in n:
        grado = "Memoria"
    else:
        grado = "Feria"

    return nome_pulito, colore, grado


def classifica_messa(intestazione, idx):
    """Ricava (chiave, etichetta, badge, momento) dai titoli brevi prima della messa."""
    testo = " | ".join(norm(r) for r in intestazione if len(r) <= 85)
    regole = [
        (("veglia pasquale", "veglia"), "veglia", "Veglia Pasquale", "VEGLIA", "vigilia"),
        (("messa della vigilia", "della vigilia", "vigilia"), "vigilia", "Messa della Vigilia", "VIGILIA", "vigilia"),
        (("cena del signore", "coena domini", "messa vespertina"), "sera", "Messa nella Cena del Signore", "SERA", "sera"),
        (("messa crismale", "crismale"), "crismale", "Messa Crismale", "MATTINA", "mattina"),
        (("messa della notte", "della notte"), "notte", "Messa della Notte", "NOTTE", "notte"),
        (("messa dell aurora", "dell aurora", "aurora"), "aurora", "Messa dell'Aurora", "AURORA", "mattina"),
        (("messa del giorno", "del giorno", "nel giorno"), "giorno", "Messa del Giorno", "GIORNO", "giorno"),
        (("prima messa", "1 messa", "i messa"), "messa_1", "Prima Messa", "1ª MESSA", "giorno"),
        (("seconda messa", "2 messa", "ii messa"), "messa_2", "Seconda Messa", "2ª MESSA", "altro"),
        (("terza messa", "3 messa", "iii messa"), "messa_3", "Terza Messa", "3ª MESSA", "altro"),
    ]
    for parole, chiave, etichetta, badge, momento in regole:
        if any(p in testo for p in parole):
            return chiave, etichetta, badge, momento
    momento = "giorno" if idx == 1 else "altro"
    return f"messa_{idx}", f"Messa {idx}", f"MESSA {idx}", momento


def costruisci_messa(intestazione, sezioni, idx):
    viste = {}
    for nome, corpo in sezioni:
        if nome in LETTURE and nome not in viste:
            viste[nome] = corpo
    if "Vangelo" not in viste:
        return None

    letture = []
    for nome in LETTURE:
        if nome not in viste:
            continue
        fonte, rif, testo = fonte_e_testo(viste[nome], nome)
        voce = {"nome": nome, "fonte": fonte, "testo": testo}
        if rif:
            voce["riferimento"] = rif
        letture.append(voce)

    vangelo = next(l for l in letture if l["nome"] == "Vangelo")
    chiave, etichetta, badge, momento = classifica_messa(intestazione, idx)
    return {
        "chiave": chiave,
        "etichetta": etichetta,
        "badge": badge,
        "momento": momento,
        "riferimento": vangelo.get("riferimento", ""),
        "vangelo": vangelo["testo"],
        "letture": letture,
    }


def scegli_principale(messe):
    """Sceglie la messa predefinita per il giorno (preferisce Messa del Giorno)."""
    for m in messe:
        if m["chiave"] == "giorno":
            return m
    for m in messe:
        if m["momento"] in ("giorno", "mattina"):
            return m
    return messe[0]


def costruisci_voce(giorno, righe):
    blocchi = estrai_messe(righe)
    if not blocchi:
        return None

    messe = []
    chiavi_usate = set()
    for idx, (intestazione, sezioni) in enumerate(blocchi, start=1):
        m = costruisci_messa(intestazione, sezioni, idx)
        if not m:
            continue
        if m["chiave"] in chiavi_usate:
            m["chiave"] = f"{m['chiave']}_{idx}"
        chiavi_usate.add(m["chiave"])
        messe.append(m)

    if not messe:
        return None

    principale = scegli_principale(messe)
    nome_cel, colore, grado = celebrazione_colore_tipo(giorno, righe)

    voce = {
        "data": giorno.isoformat(),
        "celebrazione": nome_cel,
        "tipo": grado,
        "colore": colore,
        "riferimento": principale["riferimento"],
        "vangelo": principale["vangelo"],
        "letture": principale["letture"],
    }
    # Aggiunge l'array completo solo nei giorni con più formulari (tiene snelli i JSON annuali)
    if len(messe) > 1:
        voce["messe"] = messe
    return voce


def leggi_range(inizio, fine):
    giorni, falliti = [], []
    g = inizio
    while g <= fine:
        try:
            voce = costruisci_voce(g, righe_da_html(scarica(g)))
        except Exception as e:
            print("Errore", g, e, file=sys.stderr)
            voce = None
        if voce:
            giorni.append(voce)
        else:
            falliti.append(g.isoformat())
        g += dt.timedelta(days=1)
        time.sleep(PAUSA)
    return giorni, falliti


def scrivi(nome, dati):
    with open(nome, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=1)


def assicurati_anno(anno):
    file_anno = Path(f"anno_{anno}.json")
    if file_anno.exists():
        try:
            esistente = json.loads(file_anno.read_text(encoding="utf-8"))
            if esistente.get("schema") == SCHEMA_VERSION:
                return
        except Exception:
            pass

    inizio = dt.date(anno, 1, 1)
    fine = dt.date(anno, 12, 31)
    tutti, falliti = leggi_range(inizio, fine)
    totale = (fine - inizio).days + 1
    if len(tutti) >= 0.9 * totale:
        scrivi(file_anno.name, {
            "schema": SCHEMA_VERSION,
            "anno": anno,
            "giorni": tutti,
        })
        print("OK anno", anno, len(tutti), "giorni su", totale, "saltati:", len(falliti))
    else:
        print("Anno incompleto, riprovo al prossimo run:", anno, len(tutti), "su", totale, file=sys.stderr)


def main():
    oggi = dt.datetime.now(ROMA).date()

    prossimi, falliti = leggi_range(oggi, oggi + dt.timedelta(days=GIORNI_PROSSIMI - 1))
    if not prossimi:
        print("Nessun giorno letto: controlla la pagina", file=sys.stderr)
        sys.exit(1)
    scrivi("vangelo.json", {
        "schema": SCHEMA_VERSION,
        "generato": dt.datetime.now(ROMA).isoformat(timespec="minutes"),
        "giorni": prossimi,
    })
    print("OK prossimi giorni:", len(prossimi), "saltati:", falliti)

    assicurati_anno(oggi.year)
    # Dal 15 dicembre prepara già l'anno successivo (serve per la prefestiva del 31/12 sera)
    if oggi.month == 12 and oggi.day >= 15:
        assicurati_anno(oggi.year + 1)


if __name__ == "__main__":
    main()
