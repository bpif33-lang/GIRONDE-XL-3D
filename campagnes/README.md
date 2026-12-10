# Campagnes de calage

Un dossier par campagne, nommé `AAAA-MM-JJ_objet` (exemple : `2027-01-15_frottement-7p`).

Contenu attendu :

- `campagne.yaml` : commit du modèle (branche principale de GIRONDE-XL-3D), fiche des paramètres
  utilisée, graine aléatoire, épisode simulé ;
- `plan.csv` : un jeu de paramètres par simulation, vagues EGO comprises (colonne `vague`) ;
- `erreurs.csv` : erreurs par simulation, station et indicateur ;
- le notebook de métamodèle exécuté, avec ses résultats.

Les cas TELEMAC générés et les fichiers de résultats restent hors du dépôt.
