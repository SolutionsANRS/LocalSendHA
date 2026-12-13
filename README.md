# LocalSendHA

Recevez des fichiers envoyés depuis [LocalSend](https://localsend.org/fr) sur un NAS via Home Assistant OS. Application communautaire indépendante pour Raspberry Pi 5 (aarch64) et amd64. Réception HTTPS uniquement.

[![Ajouter le dépôt dans Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FSolutionsANRS%2FLocalSendHA)

## Installer depuis la boutique

1. Cliquez sur le bouton ci-dessus et ajoutez le dépôt. Sinon, ouvrez **Paramètres → Applications → Boutique → ⋮ → Dépôts** et collez https://github.com/SolutionsANRS/LocalSendHA.
2. Actualisez la boutique, puis installez **LocalSendHA** depuis ce dépôt. La construction sur le Pi peut prendre plusieurs minutes.
3. Dans **Configuration**, définissez votre propre PIN de six chiffres et enregistrez. Sans PIN valide, seule l’interface démarre. Redémarrez après avoir configuré le PIN pour activer la réception. Activez le démarrage automatique, puis ouvrez l’interface web.

### Si vous avez installé la version locale avec Samba

Notez vos réglages. Désactivez le démarrage automatique et le chien de garde de la version locale, puis arrêtez-la. Installez la version du dépôt comme indiqué ci-dessus. Les deux installations ont des données privées séparées et utilisent les mêmes ports. Ressaisissez le PIN, le nom et le dossier dans la nouvelle version. Vérifiez la réception d’un fichier avant de retirer l’ancienne installation. Le montage du NAS dans Home Assistant reste disponible.

## Connecter le NAS

1. Sur le NAS, créez un partage dédié avec un compte qui peut lire, créer, modifier et supprimer des fichiers dans ce partage. Prévoyez un quota.
2. Ouvrez [Paramètres → Système → Stockage](https://my.home-assistant.io/redirect/storage/) puis ajoutez un stockage réseau. Choisissez l’usage **Partage**. Un stockage de type Sauvegarde ou Média ne sera pas visible ici.
3. Exemple pour **CIFS** (SMB) avec le partage Windows `\\192.168.1.50\Photos` :

| Champ | Exemple à adapter |
| --- | --- |
| Nom du montage | NAS |
| Serveur | 192.168.1.50 |
| Partage distant | Photos |
| Identifiants | Compte du NAS autorisé à écrire |

Pour NFS, utilisez le chemin exporté par le NAS. Saisissez les identifiants uniquement dans Home Assistant. Voir [le guide du stockage réseau](https://www.home-assistant.io/common-tasks/os/#network-storage).

4. Enregistrez. Revenez dans LocalSendHA et cliquez sur **Actualiser**. Choisissez le partage, puis ouvrez un dossier ou cliquez sur **Nouveau dossier**. La création est immédiate.
5. Cliquez sur **Tester l’écriture**, puis **Choisir ce dossier**. Le contrôle écrit, relit et supprime un fichier temporaire. Le chemin sélectionné est créé au besoin. Les transferts déjà acceptés conservent leur destination initiale.

## Convertir les photos HEIC en JPG

Dans **Réception**, cochez **Convertir les photos HEIC en JPG** puis cliquez sur **Enregistrer la réception**. Aucun redémarrage nécessaire. La case est décochée par défaut. Les fichiers déjà enregistrés restent inchangés.

Pour les nouveaux envois, seule la photo principale du fichier .HEIC est enregistrée en .jpg (qualité 93). Le JPEG utilise une compression avec perte. Il ne conserve pas les données de profondeur ni le HDR d’origine. Les données EXIF, y compris les coordonnées GPS éventuelles, et le profil ICC sont repris si disponibles. Un doublon reçoit un suffixe numérique.

Le traitement se fait sur le serveur, une photo à la fois. Si la conversion échoue ou si le fichier dépasse 128 Mio ou 64 mégapixels, LocalSendHA conserve le HEIC et le signale dans Activité récente.

## Recevoir des fichiers

Dans **Réception**, choisissez un nom et une limite en Mio. Cliquez sur **Enregistrer la réception**. Ce bouton fonctionne même si le NAS est hors ligne. Les préférences sont conservées dans /data/preferences.json. L’onglet Configuration de Home Assistant affiche ses propres valeurs initiales. Une valeur changée dans cet onglet peut remplacer la préférence correspondante au redémarrage. Utilisez l’interface web pour les réglages courants et Configuration pour le PIN.

Sur le même réseau, actualisez la liste des appareils dans LocalSend, envoyez une petite photo et vérifiez sa présence sur le NAS. Les doublons sont numérotés. La limite initiale est de 10 Gio par envoi avec 5 000 fichiers maximum.

- **Aucun partage détecté** — Vérifiez le type Partage et le montage CIFS/NFS dans Stockage puis redémarrez LocalSendHA si nécessaire. L’application refuse les transferts sans NAS pour protéger le disque local.
- **Appareil invisible** — Vérifiez le réseau local, le multicast IPv4 224.0.0.167 et le port 53317 TCP et UDP. Arrêtez toute autre instance LocalSend sur le même hôte.
- **Échec de transfert** — Consultez Activité récente et le journal de l’application. Vérifiez les droits, le quota et le PIN. Après cinq codes incorrects, attendez une minute.
- **Coupure** — Un fichier .localsend-….part peut subsister. Vérifiez les fichiers après arrêt de l’application. Sur un NAS sans renommage exclusif, la copie de secours peut occuper deux fois la taille du fichier et être visible pendant la copie.

## Confidentialité et état du projet

Utilisez un réseau de confiance, sans redirection de ports Internet. HTTPS utilise un certificat auto-signé. L’application partage le réseau hôte et dispose d’un accès en écriture à /share. L’interface sur le port 51848 accepte uniquement le proxy Ingress de Home Assistant. Toute personne ayant le PIN peut déposer des fichiers. Les journaux peuvent contenir les noms des fichiers reçus.

Version expérimentale. Le client de test et le stockage simulé vérifient les transferts, les erreurs, les préférences et la gestion du dossier. La validation sur matériel réel avec les applications officielles, CIFS et NFS reste à faire.

## Publier une mise à jour

Avec Python 3.13 ou 3.14 et OpenSSL dans le PATH, installez les dépendances avec `python -m pip install aiohttp==3.14.5 Pillow==13.0.0 pillow-heif==1.9.0 PyYAML` puis lancez `python test_receiver.py`. Testez sur Home Assistant OS avant diffusion. Incrémentez la version de localsend/config.yaml, mettez à jour localsend/CHANGELOG.md et publiez les modifications sur la branche principale. Les installations issues de ce dépôt peuvent détecter la mise à jour après actualisation de la boutique. Une publication GitHub seule sans changement de version ne suffit pas.

Code sous licence MIT. [Icône originale LocalSend](https://github.com/localsend/localsend/blob/main/app/assets/img/logo-128.png) distribuée sous [licence Apache 2.0](localsend/LocalSend-LICENSE). Ce projet est indépendant de LocalSend et de Home Assistant.
