# Gironde XL – outils de calage

Branche indépendante du dépôt GIRONDE-XL-3D, réservée aux outils de calage construits par le GPMB
(projet Jumeaux Numériques du Fleuve). Elle ne contient aucun fichier du modèle et **n'a pas vocation
à être fusionnée** dans la branche principale.

Méthode : hypercube latin → krigeage de l'erreur (validation croisée, enrichissement EGO) →
validation par TELEMAC. Références : Zaoui et al. 2019 ; Goeury et al. 2020.

## Organisation

| Dossier | Contenu |
|---|---|
| `config/` | `parametres.yaml` (quoi caler : paramètres, bornes), `critere.yaml` (critère J), `calage.yaml` (réglages d'une campagne : plan initial, vagues EGO, arrêt, krigeage) |
| `accueil/` | `00_ACCUEIL.ipynb` : la page de départ, à placer à la racine du JupyterHub |
| `download-forcing/` | Feuilles à placer dans le dossier `download-forcing` du JupyterHub : `calage-download-forcing.ipynb` (forçages, copie sans aucune clé) et `debits_archives_hydroportail.ipynb` (débits d'une période commencée il y a plus de 30 jours). L'outil lui-même a son propre dépôt GitLab |
| `plan/` | Générateur de plan d'expériences (hypercube latin), écriture des cas TELEMAC, lecture des réglages, orchestrateur LISOS |
| `notebooks/` | `01_calage_hydraulique.ipynb` : le notebook de travail, qui conduit un calage en sept étapes sans terminal (réglé pour une vraie campagne ; `DEMONSTRATION = True` donne des résultats fictifs). `interne/boucle_ego.ipynb` : réservé au GPMB, inutile pour un calage ; version détaillée des lots conseillés, pour les campagnes menées en commandes. `02_calage_salinite.ipynb` : quelques essais choisis à la main sur la salinité, comparés aux mesures, une fois l'hydraulique calée ; son code est dans `salinite.py` et `plan/essais_salinite.py`, et `demo_salinite.py` fournit les données fictives. `03_reception.ipynb` : contrôle d'une simulation déjà faite avec le modèle livré (outil d'aide, ne vaut pas réception) ; son code est dans `reception.py`, et `demo_reception.py` fournit les données fictives. `test_signal_de_vie.ipynb` : essai interne au GPMB. `pilote.py` enchaîne les outils ; les autres `.py` sont leurs modules |
| `campagnes/` | Une campagne par dossier : plan, référence du modèle, erreurs, métamodèle |

## Lien avec le modèle

Les outils ne copient pas le modèle. Chaque campagne indique le **commit** de la branche principale
sur lequel ses simulations ont tourné. Quand le modèle évolue (bathymétrie, Fortran…), on ouvre une
nouvelle campagne avec le nouveau commit ; les anciennes restent pour comparaison. Les outils ne
changent que si le paramétrage lui-même change (par exemple de nouvelles zones de frottement).

## Chaîne de calage

1. Fiche des paramètres → 2. plan (hypercube latin) → 3. simulations TELEMAC sur JNDF →
4. évaluation des erreurs → 5. métamodèle et vagues EGO (retour en 3) → 6. validation par TELEMAC.

Les étapes 3 à 5 se répètent par vagues avec `notebooks/interne/boucle_ego.ipynb` : le notebook propose les cas
d'une vague, puis `python plan/orchestrateur.py --vague <k> --oui` les lance sur LISOS (un commit par cas,
écrit directement dans le projet GitLab du modèle, sans copie locale ; son webhook déclenche la simulation), récupère chaque résultat dès
qu'il apparaît (`lisos-download`) et fait le bilan des cas reçus et manquants. Sans `--oui`,
l'orchestrateur vérifie tout à blanc. Pour une vraie campagne, le plus pratique est `bash plan/lancer_campagne.sh --campagne <nom> --vague <k> --reglages <fichier> --oui` : l'orchestrateur tourne en arrière-plan, son journal s'affiche et l'affichage s'arrête tout seul à la fin (Ctrl+C l'arrête plus tôt sans arrêter le calcul). Tous les réglages sont dans `config/calage.yaml`. Avant une vraie campagne, le même notebook
déroule seul la boucle sur une fonction fictive (`CAMPAGNE = None`).

Pour couvrir plusieurs conditions (vives-eaux / mortes-eaux, étiage / crue), la section `episodes` de `config/calage.yaml` liste des épisodes : chaque jeu de paramètres est simulé sur chacun d'eux (simulation `lot1_c001_<épisode>`, avec ses propres dates et fichiers de forçage écrits dans le .cas), et le critère J d'un jeu est la moyenne pondérée de ses J par épisode (colonne `episode` de erreurs.csv). Après chaque vague, `python plan/calculer_erreurs.py` compare les niveaux simulés aux observations SHOM des 8 marégraphes (`config/stations.yaml`) et complète erreurs.csv. La section `sorties` règle la période d'écriture des résultats, leur début et les variables écrites.

Les résultats de simulation et les cas générés ne sont pas versionnés ; seuls le plan, la référence
du modèle et les tableaux d'erreurs de chaque campagne le sont.
