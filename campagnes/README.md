# Campagnes de calage

Un dossier par campagne, nommé `AAAA-MM-JJ_objet` (exemple : `2027-01-15_frottement-7p`).

Contenu attendu :

- `campagne.yaml` : commit du modèle (branche principale de GIRONDE-XL-3D), fiche des paramètres
  utilisée, graine aléatoire, réglages de `config/calage.yaml` au moment du plan initial ;
- `plan.csv` : un jeu de paramètres par simulation, vagues EGO comprises (colonne `vague`) ;
- `erreurs.csv` : erreurs par simulation, station et indicateur ;
- `vague_<k>.yaml` : trace de chaque vague EGO (réglages, krigeage, cas proposés) ;
- `orchestrateur_vague_<k>.csv` : journal de l'orchestrateur (commit, heure de lancement, heure de
  réception du résultat, par cas) ;
- le notebook de métamodèle exécuté, avec ses résultats.

Les cas TELEMAC générés et les fichiers de résultats restent hors du dépôt, comme le dossier
`essai_fictif/` où tourne l'essai de la boucle EGO sur la fonction fictive.
