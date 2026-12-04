#!/usr/bin/env python3
"""Reprise a chaud du modele Gironde XL 3D (TELEMAC-3D v8p2).

Chronologie d'une journee J (T0 = J 00:00 UTC, date ecrite par LISOS dans le .cas) :

  1. preparer  : choisit l'etat de depart du segment 1.
                 - reprise valide datee de T0  -> PREVIOUS COMPUTATION FILE = cette reprise (SERAFIND)
                 - sinon                        -> init_gironde.slf (SERAFIN), mise en route de 6 h
  2. TELEMAC   : segment 1, T0 -> T0 + 24 h ; ecrit reprise_sortie.slf (etat a T0 + 24 h)
  3. verifier  : controle reprise_sortie.slf ; code retour 0 = on peut la promouvoir en
                 "dernier bon etat" (elle servira de depart a la journee J+1)
  4. segment2  : genere le .cas du segment 2 (T0 + 24 h -> T0 + 48 h) qui repart de reprise_sortie.slf
  5. TELEMAC   : segment 2

Commande utile en plus :
  sorties      : verifie l'espacement des enregistrements d'un fichier de resultats (600 s attendu)

Seuls numpy et la bibliotheque standard sont utilises.
"""
import argparse
import datetime as dt
import re
import struct
import sys
import unicodedata

import numpy as np

CAS_DEFAUT = "t3d_hydro_R45_waqtel2-gaia_T6_26012023.dat"
INIT_DEFAUT = "init_gironde.slf"
REPRISE_SORTIE = "reprise_sortie.slf"
DUREE_SEGMENT_S = 86400.0


# ---------------------------------------------------------------------------
# Lecture Selafin
# ---------------------------------------------------------------------------
def _rec(f):
    n = f.read(4)
    if len(n) < 4:
        return None
    (taille,) = struct.unpack(">i", n)
    data = f.read(taille)
    f.read(4)
    if len(data) < taille:
        raise ValueError("fichier tronque")
    return data


class Selafin:
    """Lecteur minimal (simple ou double precision, big endian)."""

    def __init__(self, chemin):
        self.chemin = chemin
        with open(chemin, "rb") as f:
            self.titre = _rec(f).decode("latin1")
            nbv1, nbv2 = struct.unpack(">2i", _rec(f))
            self.noms = [_rec(f).decode("latin1")[:16].strip() for _ in range(nbv1 + nbv2)]
            self.iparam = struct.unpack(">10i", _rec(f))
            self.date = struct.unpack(">6i", _rec(f)) if self.iparam[9] == 1 else None
            _ne, self.npoin, _ndp, _ = struct.unpack(">4i", _rec(f))
            _rec(f)  # IKLE
            _rec(f)  # IPOBO
            x = _rec(f)
            _rec(f)  # Y
            self.prec = len(x) // self.npoin
            self._debut = f.tell()
        self._dtype = ">f8" if self.prec == 8 else ">f4"

    def enregistrements(self):
        """Itere sur (temps, {variable: tableau})."""
        with open(self.chemin, "rb") as f:
            f.seek(self._debut)
            while True:
                r = _rec(f)
                if r is None:
                    return
                t = float(np.frombuffer(r, self._dtype)[0])
                valeurs = {}
                for nom in self.noms:
                    valeurs[nom] = np.frombuffer(_rec(f), self._dtype)
                yield t, valeurs

    def temps(self):
        pas = 4 + self.npoin * self.prec + 4
        res = []
        with open(self.chemin, "rb") as f:
            f.seek(self._debut)
            while True:
                r = _rec(f)
                if r is None:
                    return res
                res.append(float(np.frombuffer(r, self._dtype)[0]))
                f.seek(pas * len(self.noms), 1)

    def date_origine(self):
        if not self.date:
            return None
        return dt.datetime(*self.date)


# ---------------------------------------------------------------------------
# Edition du fichier de pilotage (.cas)
# ---------------------------------------------------------------------------
def _norm(texte):
    texte = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", texte).strip().upper()


def _cle(ligne):
    if ligne.lstrip().startswith("/"):
        return None
    m = re.match(r"^\s*([^=:/]+?)\s*[=:]", ligne)
    return _norm(m.group(1)) if m else None


def lire_cas(chemin):
    with open(chemin, encoding="utf-8") as f:
        return f.read().splitlines()


def ecrire_cas(chemin, lignes):
    with open(chemin, "w", encoding="utf-8") as f:
        f.write("\n".join(lignes) + "\n")


def _etendue(lignes, i):
    """Indice de fin (exclu) du mot-cle commencant a la ligne i (valeur sur plusieurs lignes)."""
    j = i + 1
    valeur = re.split(r"[=:]", lignes[i], maxsplit=1)[1].split("/")[0].strip()
    if valeur == "" or valeur.endswith(";"):
        while j < len(lignes) and lignes[j][:1].isspace() and lignes[j].strip().startswith("'"):
            fin = lignes[j].split("/")[0].strip()
            j += 1
            if not fin.endswith(";"):
                break
    return j


def valeur(lignes, cle):
    cle = _norm(cle)
    for i, l in enumerate(lignes):
        if _cle(l) == cle:
            j = _etendue(lignes, i)
            bloc = " ".join(x.split("/")[0] for x in lignes[i:j])
            return re.split(r"[=:]", bloc, maxsplit=1)[1].strip()
    return None


def fixer(lignes, cle, val):
    """Remplace (ou ajoute en fin de fichier) la valeur d'un mot-cle."""
    nouvelle = f"{cle} = {val}"
    for i, l in enumerate(lignes):
        if _cle(l) == _norm(cle):
            j = _etendue(lignes, i)
            return lignes[:i] + [nouvelle] + lignes[j:]
    return lignes + [nouvelle]


def date_cas(lignes):
    v = valeur(lignes, "ORIGINAL DATE OF TIME")
    if not v:
        raise SystemExit("ORIGINAL DATE OF TIME absent du .cas")
    a, m, j = (int(x) for x in v.replace("'", "").split(";")[:3])
    h = valeur(lignes, "ORIGINAL HOUR OF TIME")
    hh = [int(x) for x in h.replace("'", "").split(";")] if h else [0, 0, 0]
    return dt.datetime(a, m, j, *hh)


def _q(nom):
    return "'" + nom + "'"


# ---------------------------------------------------------------------------
# Controles
# ---------------------------------------------------------------------------
PLAGES = {  # prefixe du nom de variable -> (min, max) plausibles
    "ELEVATION Z": (-60.0, 20.0),
    "VELOCITY U": (-6.0, 6.0),
    "VELOCITY V": (-6.0, 6.0),
    "VELOCITY W": (-1.0, 1.0),
    "SALINITE": (-0.5, 42.0),
    "TEMPERATURE": (-2.0, 35.0),
}


def controler_reprise(chemin, date_attendue):
    """Retourne la liste des problemes (vide si la reprise est utilisable)."""
    pb = []
    try:
        s = Selafin(chemin)
        recs = list(s.enregistrements())
    except FileNotFoundError:
        return [f"{chemin} introuvable"]
    except Exception as e:  # fichier tronque ou illisible
        return [f"{chemin} illisible : {e}"]
    if not recs:
        return [f"{chemin} ne contient aucun enregistrement"]
    t, vals = recs[-1]
    if s.prec != 8:
        pb.append("reprise en simple precision (SERAFIN) : SERAFIND attendu")
    d0 = s.date_origine()
    if d0 is None:
        pb.append("date absente de l'en-tete")
    else:
        d = d0 + dt.timedelta(seconds=round(t))
        if date_attendue is not None and d != date_attendue:
            pb.append(f"date de l'etat {d:%Y-%m-%d %H:%M} au lieu de {date_attendue:%Y-%m-%d %H:%M}")
    for nom, v in vals.items():
        if not np.all(np.isfinite(v)):
            pb.append(f"{nom} : valeurs non numeriques (NaN/Inf)")
            continue
        for prefixe, (lo, hi) in PLAGES.items():
            if nom.upper().startswith(prefixe) and (v.min() < lo or v.max() > hi):
                pb.append(f"{nom} hors plage [{lo}, {hi}] : min {v.min():.3g}, max {v.max():.3g}")
    return pb


# ---------------------------------------------------------------------------
# Commandes
# ---------------------------------------------------------------------------
def cmd_controler(a):
    t0 = date_cas(lire_cas(a.cas))
    pb = controler_reprise(a.reprise, t0)
    if pb:
        print("Reprise refusee :\n  - " + "\n  - ".join(pb))
        return 1
    print(f"Reprise utilisable : etat du {t0:%Y-%m-%d %H:%M}")
    return 0


def cmd_preparer(a):
    lignes = lire_cas(a.cas)
    t0 = date_cas(lignes)
    if a.reprise:
        pb = controler_reprise(a.reprise, t0)
        if not pb:
            lignes = fixer(lignes, "PREVIOUS COMPUTATION FILE", _q(a.reprise))
            lignes = fixer(lignes, "PREVIOUS COMPUTATION FILE FORMAT", "'SERAFIND'")
            lignes = fixer(lignes, "INITIAL TIME SET TO ZERO", "YES")
            ecrire_cas(a.cas, lignes)
            print(f"DEPART A CHAUD : {a.reprise} (etat du {t0:%Y-%m-%d %H:%M})")
            return 0
        print("Reprise refusee :\n  - " + "\n  - ".join(pb))
    else:
        print("Aucune reprise fournie.")
    lignes = fixer(lignes, "PREVIOUS COMPUTATION FILE", _q(a.init))
    lignes = fixer(lignes, "PREVIOUS COMPUTATION FILE FORMAT", "'SERAFIN '")
    lignes = fixer(lignes, "INITIAL TIME SET TO ZERO", "YES")
    ecrire_cas(a.cas, lignes)
    print(f"DEPART DE SECOURS : {a.init} (mise en route d'environ 6 h)")
    return 2  # signale le repli sans bloquer la chaine


def _suffixe(nom, suffixe):
    nom = nom.strip().strip("'")
    base, ext = (nom.rsplit(".", 1) + [""])[:2] if "." in nom else (nom, "")
    return _q(f"{base}{suffixe}.{ext}" if ext else f"{base}{suffixe}")


def cmd_segment2(a):
    lignes = lire_cas(a.cas)
    for cle in ("3D RESULT FILE", "2D RESULT FILE"):
        v = valeur(lignes, cle)
        if v:
            lignes = fixer(lignes, cle, _suffixe(v, "_seg2"))
    lignes = fixer(lignes, "PREVIOUS COMPUTATION FILE", _q(a.reprise))
    lignes = fixer(lignes, "PREVIOUS COMPUTATION FILE FORMAT", "'SERAFIND'")
    # le temps continue : t = 86400 s au depart, les forcages sont lus a partir de T0 + 24 h
    lignes = fixer(lignes, "INITIAL TIME SET TO ZERO", "NO")
    lignes = fixer(lignes, "RESTART MODE", "NO")
    sortie = a.sortie or a.cas.rsplit(".", 1)[0] + "_seg2." + a.cas.rsplit(".", 1)[1]
    ecrire_cas(sortie, lignes)
    print(f"Segment 2 ecrit : {sortie}")
    return 0


def cmd_verifier(a):
    t0 = date_cas(lire_cas(a.cas))
    attendue = t0 + dt.timedelta(seconds=DUREE_SEGMENT_S)
    pb = controler_reprise(a.reprise, attendue)
    if pb:
        print("REPRISE NON VALIDE - ne pas promouvoir :\n  - " + "\n  - ".join(pb))
        return 1
    print(f"REPRISE VALIDE : etat du {attendue:%Y-%m-%d %H:%M}, peut devenir le dernier bon etat")
    return 0


def cmd_sorties(a):
    code = 0
    for chemin in a.fichiers:
        s = Selafin(chemin)
        t = np.array(s.temps())
        if len(t) < 2:
            print(f"{chemin} : {len(t)} enregistrement(s)")
            code = 1
            continue
        ecarts = np.unique(np.round(np.diff(t), 3))
        ok = len(ecarts) == 1 and abs(ecarts[0] - a.periode) < 1e-3
        print(f"{chemin} : {len(t)} enregistrements de {t[0]:.0f} s a {t[-1]:.0f} s, "
              f"ecart(s) {ecarts.tolist()} s -> {'OK' if ok else 'ANOMALIE'}")
        code |= 0 if ok else 1
    return code


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)

    q = sp.add_parser("preparer", help="choisir l'etat de depart du segment 1")
    q.add_argument("--cas", default=CAS_DEFAUT)
    q.add_argument("--reprise", help="dernier bon etat recupere (absent = depart de secours)")
    q.add_argument("--init", default=INIT_DEFAUT)
    q.set_defaults(f=cmd_preparer)

    q = sp.add_parser("controler", help="la reprise est-elle utilisable comme depart du .cas ?")
    q.add_argument("--cas", default=CAS_DEFAUT)
    q.add_argument("--reprise", required=True)
    q.set_defaults(f=cmd_controler)

    q = sp.add_parser("verifier", help="controler reprise_sortie.slf avant promotion")
    q.add_argument("--cas", default=CAS_DEFAUT)
    q.add_argument("--reprise", default=REPRISE_SORTIE)
    q.set_defaults(f=cmd_verifier)

    q = sp.add_parser("segment2", help="generer le .cas du segment 2")
    q.add_argument("--cas", default=CAS_DEFAUT)
    q.add_argument("--reprise", default=REPRISE_SORTIE)
    q.add_argument("--sortie")
    q.set_defaults(f=cmd_segment2)

    q = sp.add_parser("sorties", help="verifier la periode des sorties")
    q.add_argument("fichiers", nargs="+")
    q.add_argument("--periode", type=float, default=600.0)
    q.set_defaults(f=cmd_sorties)

    a = p.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
