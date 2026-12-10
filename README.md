# Gironde XL – outils de calage

Branche indépendante du dépôt GIRONDE-XL-3D, réservée aux outils de calage construits par le GPMB
(projet Jumeaux Numériques du Fleuve). Elle ne contient aucun fichier du modèle et **n'a pas vocation
à être fusionnée** dans la branche principale.

Méthode : hypercube latin → krigeage de l'erreur (validation croisée, enrichissement EGO) →
validation par TELEMAC. Références : Zaoui et al. 2019 ; Goeury et al. 2020.

## Organisation

| Dossier | Contenu |
|---|---|
| `config/` | Fiche des paramètres de calage : noms, bornes, échelles, zones du Fortran concernées |
| `plan/` | Générateur de plan d'expériences (hypercube latin) et écriture des cas TELEMAC |
| `notebooks/` | Notebook de métamodèle (krigeage, validation croisée, EGO) |
| `campagnes/` | Une campagne par dossier : plan, référence du modèle, erreurs, métamodèle |

## Lien avec le modèle

Les outils ne copient pas le modèle. Chaque campagne indique le **commit** de la branche principale
sur lequel ses simulations ont tourné. Quand le modèle évolue (bathymétrie, Fortran…), on ouvre une
nouvelle campagne avec le nouveau commit ; les anciennes restent pour comparaison. Les outils ne
changent que si le paramétrage lui-même change (par exemple de nouvelles zones de frottement).

## Chaîne de calage

1. Fiche des paramètres → 2. plan (hypercube latin) → 3. simulations TELEMAC sur JNDF →
4. évaluation des erreurs → 5. métamodèle et vagues EGO (retour en 3) → 6. validation par TELEMAC.

Les résultats de simulation et les cas générés ne sont pas versionnés ; seuls le plan, la référence
du modèle et les tableaux d'erreurs de chaque campagne le sont.
