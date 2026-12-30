"""Lecture et écriture directes dans le projet GitLab du modèle, sans copie locale.

    d = DepotGitLab("90877388", branche="main")      # numéro du projet, ou son adresse complète
    d.controler()                                    # accès, branche, droit d'écrire
    d.lire("t3d_hydro.dat")                          # contenu (octets) d'un fichier
    d.envoyer("calage essai lot1_c001", {"t3d_hydro.dat": octets})   # un commit -> son identifiant

Le jeton GitLab n'est jamais demandé, ni affiché, ni recopié sur le disque. Il est lu au moment de
l'envoi : dans la variable d'environnement GITLAB_TOKEN si elle existe, sinon dans la feuille
download forcing, où il est déjà écrit (voir jetons_disponibles).
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
MOTIF_JETON = re.compile(r"glpat-[A-Za-z0-9_\-]{15,}(?:\.[A-Za-z0-9_\-]+)*")
ECRITURE = 30                       # niveau « Developer » de GitLab : le premier qui peut écrire


def feuilles_download_forcing(profondeur: int = 5) -> list[Path]:
    """Feuilles Jupyter de download forcing trouvées dans l'espace de l'utilisateur."""
    trouvees = {}
    for base in dict.fromkeys([Path.home(), *RACINE.parents[:2]]):
        if base == Path("/"):
            continue
        for dossier, sous, fichiers in os.walk(base):
            rang = len(Path(dossier).relative_to(base).parts)
            sous[:] = [s for s in sous if not s.startswith(".") and s not in ("node_modules", "campagnes")
                       and rang < profondeur]
            for f in fichiers:
                if f.endswith(".ipynb") and "forcing" in f.lower():
                    trouvees[(Path(dossier) / f).resolve()] = None
    return list(trouvees)


def jetons_disponibles(feuille: str | Path | None = None) -> list[tuple[str, str]]:
    """(jeton, endroit où il a été lu), dans l'ordre d'essai."""
    sortie = []
    if os.environ.get("GITLAB_TOKEN"):
        sortie.append((os.environ["GITLAB_TOKEN"], "la variable GITLAB_TOKEN"))
    for f in [Path(feuille).expanduser()] if feuille else feuilles_download_forcing():
        try:
            texte = f.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise RuntimeError(f"feuille download forcing illisible : {f}") from e
        sortie += [(j, f"la feuille {f.name}") for j in dict.fromkeys(MOTIF_JETON.findall(texte))]
    return sortie


class ErreurGitLab(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class DepotGitLab:
    def __init__(self, projet: str | int, branche: str = "main", feuille_jeton: str | Path | None = None):
        projet = str(projet).strip().rstrip("/")
        m = re.fullmatch(r"(https?://[^/]+)/(.+?)(?:\.git)?", projet)
        self.hote, ident = (m[1], m[2]) if m else ("https://gitlab.com", projet)
        self.api = f"{self.hote}/api/v4/projects/{urllib.parse.quote(ident, safe='')}"
        self.projet, self.branche, self.feuille_jeton = projet, str(branche), feuille_jeton
        self.adresse, self.source_jeton, self._jeton = projet, None, None

    # ------------------------------------------------------------------ appels
    def _appel(self, chemin: str, corps: dict | None = None, jeton: str | None = None, essais: int = 3) -> bytes:
        requete = urllib.request.Request(self.api + chemin, method="POST" if corps else "GET",
                                         data=json.dumps(corps).encode() if corps else None)
        requete.add_header("Content-Type", "application/json")
        jeton = jeton or self._jeton
        if jeton:
            requete.add_header("PRIVATE-TOKEN", jeton)
        for k in range(1 if corps else essais):          # un envoi n'est jamais répété à l'aveugle
            try:
                with urllib.request.urlopen(requete, timeout=60) as rep:
                    return rep.read()
            except urllib.error.HTTPError as e:
                if e.code < 500 or corps or k == essais - 1:
                    detail = e.read().decode(errors="replace")[:200]
                    raise ErreurGitLab(f"GitLab a refusé la demande (code {e.code}) : {detail}", e.code) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if corps or k == essais - 1:
                    raise ErreurGitLab(f"GitLab ne répond pas ({getattr(e, 'reason', e)})") from None
            time.sleep(2 * (k + 1))
        raise ErreurGitLab("GitLab ne répond pas")

    def _json(self, chemin: str, corps: dict | None = None, jeton: str | None = None):
        return json.loads(self._appel(chemin, corps, jeton))

    # ------------------------------------------------------------------ contrôles
    def controler(self) -> None:
        """Choisit un jeton qui peut écrire dans ce projet ; vérifie que la branche accepte les envois."""
        candidats = jetons_disponibles(self.feuille_jeton)
        if not candidats:
            raise ErreurGitLab("aucun jeton GitLab trouvé. L'outil le lit dans la feuille download forcing : indiquez "
                               "son chemin avec FEUILLE_DOWNLOAD_FORCING (cellule 1.1)")
        refus = "ce projet est introuvable"
        for jeton, source in candidats:
            try:
                p = self._json("", jeton=jeton)
                b = self._json(f"/repository/branches/{urllib.parse.quote(self.branche, safe='')}", jeton=jeton)
            except ErreurGitLab as e:
                if e.code is None:
                    raise
                if e.code == 404 and "ranch" in str(e):
                    raise ErreurGitLab(f"la branche « {self.branche} » n'existe pas dans le projet GitLab") from None
                continue
            droits = p.get("permissions") or {}
            niveau = max((droits.get(c) or {}).get("access_level", 0) for c in ("project_access", "group_access"))
            if niveau < ECRITURE:
                refus = "le jeton lu n'a pas le droit d'écrire dans ce projet"
                continue
            if b.get("can_push") is False:
                refus = f"la branche « {self.branche} » est protégée : le jeton lu ne peut pas y écrire"
                continue
            self._jeton, self.source_jeton = jeton, source
            self.adresse = p.get("web_url", self.projet)
            return
        raise ErreurGitLab(f"{refus} ({self.projet}, jetons essayés : {len(candidats)})")

    # ------------------------------------------------------------------ fichiers et commits
    def lire(self, fichier: str, ref: str | None = None) -> bytes:
        q = urllib.parse.quote(fichier, safe="")
        return self._appel(f"/repository/files/{q}/raw?ref={urllib.parse.quote(ref or self.branche, safe='')}")

    def tete(self) -> dict:
        """Dernier commit de la branche."""
        return self._json(f"/repository/branches/{urllib.parse.quote(self.branche, safe='')}")["commit"]

    def commits(self, n: int = 500) -> list[dict]:
        sortie = []
        for page in range(1, (n - 1) // 100 + 2):
            lot = self._json(f"/repository/commits?ref_name={urllib.parse.quote(self.branche, safe='')}"
                             f"&per_page=100&page={page}")
            sortie += lot
            if len(lot) < 100:
                break
        return sortie[:n]

    def envoyer(self, message: str, fichiers: dict[str, bytes]) -> str:
        """Un seul commit pour tous les fichiers ; renvoie son identifiant."""
        actions = [{"action": "update", "file_path": nom, "encoding": "base64",
                    "content": base64.b64encode(contenu).decode()} for nom, contenu in fichiers.items()]
        try:
            return self._json("/repository/commits", {"branch": self.branche, "commit_message": message,
                                                      "actions": actions})["id"]
        except ErreurGitLab as e:
            if e.code is not None and e.code < 500:
                raise
            time.sleep(3)                       # réponse perdue : l'envoi a peut-être abouti
            tete = self.tete()
            if tete["title"] == message and all(self.lire(n, tete["id"]) == c for n, c in fichiers.items()):
                return tete["id"]
            raise
