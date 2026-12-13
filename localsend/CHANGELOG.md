# 0.4.0

- Nouvelle case dans Réception pour convertir les prochains envois HEIC en JPG. Désactivée par défaut. Le HEIC est conservé si la conversion échoue.

# 0.3.1

- L’interface démarre même si le PIN est absent ou invalide. La réception reste suspendue jusqu’à la saisie de six chiffres dans Configuration, suivie d’un redémarrage.
- L’interface signale un port LocalSend déjà occupé. Elle utilise désormais le port Ingress 51848 pour éviter un conflit avec la version locale 0.3.0.
- La réception par IP reste disponible si la découverte multicast échoue.

# 0.3.0

- Nom et limite enregistrables indépendamment du NAS, avec nouvelle annonce réseau.
- Guide de connexion du NAS, lien vers Stockage et affichage des dossiers vides.
- Nouvelle présentation claire et sombre avec l’icône LocalSend.
- Première distribution via le dépôt public SolutionsANRS/LocalSendHA.

# 0.2.0

- Nouveau nom LocalSendHA et page intégrée à Home Assistant.
- Sélection des partages et dossiers, création, espace libre et test d’écriture.
- Activité récente et diagnostic des erreurs.
- Remplacement des caractères incompatibles dans les noms de photos et copie de secours pour les NAS qui refusent le renommage exclusif.

