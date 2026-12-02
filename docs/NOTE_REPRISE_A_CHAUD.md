# Reprise à chaud : note de mise en œuvre sur LISOS

Chaque simulation doit repartir de l'état calculé la veille (la « reprise »), au lieu de l'état figé `init_gironde.slf` du 16/02/2025. Cela supprime les 6 h de mise en route.

## Ce que les tests LISOS du 02/12/2026 ont montré

| Mot-clé dans le .cas | Accepté par LISOS |
|---|---|
| `GRAPHIC PRINTOUT PERIOD = 20` (sorties toutes les 10 min) | oui |
| `RESTART MODE = YES` | oui |
| `RESTART FILE = 'reprise_sortie.slf'` | oui |
| `RESTART FILE PRINTOUT PERIOD = 2880` | **non** : LISOS ne crée pas `steering_content_en.cas` et le calcul ne démarre pas |
| `PREVIOUS COMPUTATION FILE FORMAT` | à tester (calcul du 01/12) |

TELEMAC v8p2 connaît `RESTART FILE PRINTOUT PERIOD`, mais pas la liste de mots-clés utilisée par LISOS pour préparer le fichier. À demander à l'équipe LISOS : version de TELEMAC des machines de calcul, et ajout de ce mot-clé.

Sans ce mot-clé, TELEMAC n'écrit la reprise qu'en fin de calcul. Pour le test, le calcul du 30/11 dure donc 24 h et sa reprise correspond au 01/12 00:00.

## Choix de l'état de départ : `scripts/choisir_depart.sh`

Un fichier de pilotage TELEMAC ne peut pas dire « ce fichier, sinon l'autre ». Le .cas lit donc toujours le même nom :

```
PREVIOUS COMPUTATION FILE =
   'etat_depart.slf'
```

Avant le calcul, le batch copie derrière ce nom :

- la reprise de la veille si elle est valide (date = `ORIGINAL DATE OF TIME` du .cas, double précision, pas de valeur aberrante) : départ à chaud, format `'SERAFIND'` ;
- sinon `init_gironde.slf` : départ de secours, format `'SERAFIN '`, environ 6 h de mise en route.

Il écrit lui-même la ligne `PREVIOUS COMPUTATION FILE FORMAT` du .cas.

```bash
scripts/choisir_depart.sh reprise_veille.slf                       # fichier local
scripts/choisir_depart.sh gs://<bucket>/reprise/dernier_bon.slf    # ou depuis GCP
# code retour : 0 = départ à chaud, 2 = départ de secours, 1 = erreur
```

Le contrôle de la reprise utilise `scripts/reprise_chaud.py` (python3 + numpy). Sans python, le batch se contente de vérifier que le fichier existe et n'est pas vide.

## Chronologie, jour après jour

1. `choisir_depart.sh` : reprise produite la veille, ou `init_gironde.slf` à défaut.
2. Calcul TELEMAC, sorties toutes les 10 min, écriture de `reprise_sortie.slf`.
3. Si le calcul s'est terminé normalement, `reprise_sortie.slf` est conservé et sert de reprise le lendemain.

## Ce qui reste à faire côté LISOS

- Appeler `choisir_depart.sh` avant `telemac3d.py`.
- Conserver `reprise_sortie.slf` à la fin du calcul (bucket GCP recommandé, pas GitLab).
- Ajouter `RESTART FILE PRINTOUT PERIOD` à la liste des mots-clés acceptés, pour écrire la reprise à 24 h dans une prévision de 48 h.

## Limite connue : GAIA en v8p2

L'état sédimentaire de GAIA (couches de vase, évolution du fond) n'est pas repris en v8p2. Chaque jour, le fond repart de son état initial alors que l'hydraulique reprend l'état de la veille. Une reprise complète de GAIA demande la version 8p5 ou plus récente.
