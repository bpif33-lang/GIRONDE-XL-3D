# Reprise à chaud et sorties à 10 minutes

Chaque simulation repart de l'état calculé la veille au lieu de l'état figé `init_gironde.slf` (16/02/2025). La mise en route de 6 h disparaît, sauf en cas de secours.

## Ce qui change dans le modèle

Fichier `t3d_hydro_R45_waqtel2-gaia_T6_26012023.dat` (nom inchangé, LISOS continue d'y écrire la date et le nom des résultats) :

| Mot-clé | Avant | Après |
|---|---|---|
| `NUMBER OF TIME STEPS` | 8640 (3 j) | 2880 (24 h = segment 1) |
| `GRAPHIC PRINTOUT PERIOD` | 120 (1 h) | 20 (10 min) |
| `PREVIOUS COMPUTATION FILE FORMAT` | absent (SERAFIN) | `'SERAFIN '` ou `'SERAFIND'`, réécrit par le script |
| `RESTART MODE` / `RESTART FILE` | absents | `YES` / `'reprise_sortie.slf'` (état à T0 + 24 h, double précision) |

En TELEMAC-3D v8p2, le fichier de reprise ne contient que le dernier pas de temps du calcul. La simulation de 48 h est donc coupée en deux segments de 24 h :

- **Segment 1 (T0 → T0 + 24 h)** : écrit `reprise_sortie.slf`, qui sert de départ au segment 2 et à la journée suivante.
- **Segment 2 (T0 + 24 h → T0 + 48 h)** : généré par le script, il repart de `reprise_sortie.slf` sans remettre le temps à zéro. Les forçages sont donc lus à partir de t = 86 400 s. Ses résultats portent le suffixe `_seg2`.

WAQTEL et GAIA restent actifs. GAIA n'a pas de reprise propre en v8p2 : le fond sédimentaire repart de la géométrie à chaque calcul, comme aujourd'hui.

## Chronologie, jour après jour

T0 = J 00:00 UTC. LISOS fournit les forçages de J à J + 3.

| Étape | Jour J | Jour J + 1 |
|---|---|---|
| 1. Départ | `preparer` : dernier bon état daté de J 00:00 (produit à J − 1) → départ à chaud ; sinon `init_gironde.slf` | dernier bon état = celui produit à J, daté de J + 1 00:00 → départ à chaud |
| 2. Segment 1 | calcul J 00:00 → J + 1 00:00, sorties toutes les 10 min | calcul J + 1 → J + 2 |
| 3. Contrôle | `verifier` sur `reprise_sortie.slf` ; si OK, il devient le dernier bon état | idem |
| 4. Segment 2 | `segment2`, puis calcul J + 1 00:00 → J + 2 00:00 | calcul J + 2 → J + 3 |

Chaque jour recalcule donc la journée en cours avec les forçages les plus récents, en partant de l'état calculé la veille pour ce même instant.

Si la journée J échoue, le dernier bon état reste celui daté de J 00:00. À J + 1, sa date ne correspond plus à J + 1 00:00 : `preparer` le refuse et repart de `init_gironde.slf`, avec 6 h de mise en route.

## Commandes pour LISOS

```bash
# 1. récupérer le dernier bon état (son absence n'est pas une erreur)
gcloud storage cp gs://<bucket>/reprise/dernier_bon.slf reprise_depart.slf || true
python3 scripts/reprise_chaud.py preparer --reprise reprise_depart.slf
#    code 0 = départ à chaud, 2 = départ de secours sur init_gironde.slf

# 2. segment 1
telemac3d.py t3d_hydro_R45_waqtel2-gaia_T6_26012023.dat --ncsize=<N>

# 3. contrôle puis promotion (seulement si le segment 1 s'est terminé normalement)
python3 scripts/reprise_chaud.py verifier \
  && gcloud storage cp reprise_sortie.slf gs://<bucket>/reprise/provisoire/<AAAAMMJJ>.slf \
  && gcloud storage cp gs://<bucket>/reprise/provisoire/<AAAAMMJJ>.slf gs://<bucket>/reprise/dernier_bon.slf

# 4. segment 2
python3 scripts/reprise_chaud.py segment2
telemac3d.py t3d_hydro_R45_waqtel2-gaia_T6_26012023_seg2.dat --ncsize=<N>

# contrôle de la période des sorties (600 s attendues)
python3 scripts/reprise_chaud.py sorties gir2dNH_*.slf gir3dNH_*.slf
```

`verifier` refuse un fichier absent, tronqué, en simple précision, d'une autre date que T0 + 24 h, ou contenant des valeurs non numériques ou hors plage (cote, vitesses, salinité, température).

## Volume des sorties

Le maillage compte 58 251 nœuds en 2D et 524 259 en 3D (9 plans). Par segment de 24 h, il y a 145 enregistrements :

- 3D (Z, U, V) : environ 6,3 Mo par enregistrement, soit environ 0,9 Go ;
- 2D (9 variables) : environ 2,1 Mo par enregistrement, soit environ 0,3 Go.

## Points à valider lors du premier essai

- [ ] Le segment 1 écrit `reprise_sortie.slf` en partant de `init_gironde.slf` (SERAFIN).
- [ ] Un calcul qui lit une reprise et en écrit une nouvelle fonctionne en v8p2r1 (des problèmes ont été signalés sur d'anciennes versions).
- [ ] Le début du segment 2 ne montre pas de mise en route (pas d'oscillation de la cote).
- [ ] Les sorties sont bien espacées de 600 s (`sorties`).
- [ ] Le lendemain, `preparer` part à chaud.
