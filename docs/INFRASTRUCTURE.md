# Infrastructure LiteRev

## Serveurs Hetzner

| Nom | IP publique | IP privée | Rôle |
|-----|-------------|-----------|------|
| literev-app-01 | 62.238.39.50 | - | API FastAPI + Frontend Nginx |
| literev-db-01 | 62.238.34.180 | 10.10.1.10 | PostgreSQL + pgvector |

## Connexion DB

```bash
PGPASSWORD='...' psql -h 10.10.1.10 -U literev -d literev
```

## Déploiement

### Automatique (CI/CD - GitHub Actions)

Trois workflows GitHub Actions :

1. **`deploy.yml`** - sur chaque PR et chaque push sur `main`, le job CI « Build & checks »
   (Ubuntu 24.04, un service PostgreSQL 14 avec pgvector, la version de la production) :
   syntaxe Python (`compileall` du backend, des scripts et des outils), lint (`ruff check api
   tests scripts`), résolution de `requirements.txt` aux versions de `constraints.txt`, toute
   la suite `pytest` dans l'environnement de `requirements-dev.txt` aux mêmes versions, refus
   d'un test sauté dont la raison n'est pas dans `tests/skip_reasons.txt`
   (`scripts/check_skips.py`), rapport `pip-audit` (rapport seulement), puis frontend
   (`npm ci`, `npm run build`, `npm run lint`, `npm test`) et test de fumée navigateur
   (`scripts/smoke_e2e.py`, Playwright, sur une base jetable). Sur un push sur `main`, le job
   « Deploy to production » (environnement GitHub « production ») écrit dans le fichier
   d'environnement du serveur les clés que cet environnement garde, exécute `deploy.sh` par
   SSH sur le commit que la CI a testé (`DEPLOY_SHA`), avec le frontend que la CI a construit,
   puis un test de fumée (`/health` lu par `scripts/check_health.py`, et
   `/corpus/fulltext-stats` avec la clé maîtresse) ; s'il échoue, `deploy.sh --rollback`.
   Le détail : `docs/ops-runbook.md`, section 24.
2. **`server-command.yml`** - déclenchement manuel (onglet *Actions* → *Server command (manual)* → *Run workflow*), dans l'environnement « production-admin », pour lancer une commande ponctuelle et journalisée sur le serveur : `diagnose` (en mode public : états et comptes, sans journal), `migrate`, `restart`, `deploy`, ou une commande libre (`custom`). Les options `logs` et `pipeline-status` n'existent plus : le journal public d'un workflow ne doit rien en montrer.
3. **`demo-video.yml`** - déclenchement manuel : tourne la vidéo de démonstration (`docs/demo-video.md`).

#### Configuration initiale (une seule fois)

1. **Clé SSH** : la clé publique `claude-code-session` est déjà installée dans `/root/.ssh/authorized_keys` sur app-01. La clé privée correspondante sert de secret GitHub. *(Pour une rotation propre, régénérer une paire `ssh-keygen -t ed25519`, remplacer la ligne dans `authorized_keys`, et mettre à jour le secret.)*

2. Dans GitHub → repo → **Settings → Environments**, les environnements « production » (le déploiement) et « production-admin » (la commande serveur) portent chacun ces secrets :

   | Secret | Valeur |
   |--------|--------|
   | `DEPLOY_SSH_KEY` | clé privée correspondant à `claude-code-session` (bloc complet `-----BEGIN...END-----`) |
   | `DEPLOY_HOST` | `62.238.39.50` |
   | `DEPLOY_USER` | `root` |
   | `DEPLOY_HOST_KEY` | (secret ou variable, recommandé) la clé d'hôte du serveur : posée, `scripts/ssh_to_server.sh` refuse un serveur qui en présente une autre ; absente, la première rencontrée est acceptée (`docs/ops-runbook.md`, section 24) |
   | `DEPLOY_REQUIRE_HOST_KEY` | (variable, à poser une fois `DEPLOY_HOST_KEY` en place) `1` : sans `DEPLOY_HOST_KEY`, `scripts/ssh_to_server.sh` échoue avant toute connexion au lieu d'accepter la première clé rencontrée, et aucun secret ne part (`docs/ops-runbook.md`, section 24) |

   > La clé n'est volontairement PAS restreinte à `deploy.sh` (pas de `command=`) car le workflow manuel a besoin d'exécuter `migrate`/`custom`. Toute commande passe donc par GitHub Actions et y est journalisée.

#### Configuration et clés du serveur

Le fichier que lit le service, la place de chaque clé (ce fichier, les environnements GitHub
qui y écrivent) et la façon d'en vérifier une sans la voir sont décrits à un seul endroit :
`docs/ops-runbook.md`, section 10 (« Keys: where each one lives »). Chaque nom de variable que
le code lit, avec sa valeur par défaut, est dans `.env.example`. Jamais une valeur de clé dans
ce dépôt.

### Manuel (secours)

```bash
cd /opt/literev-api && sudo bash deploy.sh             # la tête de main ; --rollback : la version d'avant
```

## nginx, le proxy de l'API et les en-têtes

### Ce que l'on voit de l'extérieur (29 octobre 2026)

- nginx 1.18.0 (Ubuntu) sert les pages et `/assets/` depuis `/var/www/literev-frontend/`,
  et relaie `/api/` vers l'API en retirant le préfixe (`/api/health` → `/health`).
- `gzip on;` vient du `nginx.conf` d'Ubuntu, avec la liste de types par défaut : le seul
  HTML était compressé, pas le bundle de 862 ko ni le JSON de l'API (audit A0-07).
- Les blocs `location` de `/`, de `/assets/` et des images posent leurs propres
  `add_header` (`Cache-Control`, `Pragma`, `Expires`). Règle de nginx : un bloc qui pose
  un seul `add_header` n'hérite d'AUCUN `add_header` des niveaux au-dessus.

### Ce que `deploy.sh` écrit à chaque déploiement (étape 7)

Chaque fichier n'est écrit que s'il a changé ; `nginx -t` le valide avant tout
`systemctl reload nginx` ; sur un refus, la version précédente est remise en place (un
fichier qui n'existait pas est retiré), nginx n'est pas rechargé, et le journal du
déploiement donne la ligne d'erreur de `nginx -t`. nginx n'est jamais redémarré.

| Fichier | Contenu |
|---|---|
| `/etc/nginx/conf.d/literev-uploads.conf` | `client_max_body_size 32m;` (au-dessus de la limite de l'API, pour que ce soit elle qui réponde) |
| `/etc/nginx/conf.d/literev-headers.conf` | niveau http : `server_tokens off;`, `gzip_vary on;`, `gzip_proxied any;`, `gzip_comp_level 5;`, `gzip_min_length 1024;`, `gzip_types` du JavaScript, du CSS, du JSON et du SVG ; une `map` par en-tête ; l'inclusion de l'extrait ci-dessous |
| `/etc/nginx/snippets/literev-headers.conf` | les cinq `add_header ... always;` : `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy: frame-ancestors 'self'` |
| le fichier du site (`/etc/nginx/sites-enabled/`) | une ligne `include /etc/nginx/snippets/literev-headers.conf;` dans chaque bloc qui pose ses propres `add_header`, et rien d'autre (ci-dessous) |
| `/etc/nginx/snippets/literev-demo.conf` | la vidéo de démo : `location ^~ /demo/ { include .../literev-headers.conf; types { video/mp4 mp4; text/vtt vtt; image/jpeg jpg jpeg; } add_header Cache-Control "no-cache"; }`. Le bloc `/` du site pose `no-cache, no-store` : chaque ouverture retéléchargeait les 17 à 19 Mo de la vidéo, et les sous-titres partaient en `application/octet-stream` (le `mime.types` de nginx n'a pas `vtt`). `no-cache` les fait revalider par l'ETag (304 quand rien n'a changé ; `scripts/demo_publish.sh` remplace chaque fichier par un rename) |
| le bloc server du site qui pose `root /var/www/literev-frontend` | une ligne `include /etc/nginx/snippets/literev-demo.conf;` avant sa première `location`, sauf s'il a déjà sa propre location `/demo/` (le journal le nomme alors) |

- Une directive que `nginx.conf` (ou un autre fichier de `conf.d`) pose déjà n'est pas
  réécrite : posée deux fois au même niveau, `nginx -t` refuserait le fichier entier. Le
  fichier écrit le dit en commentaire (`# gzip : déjà posé par /etc/nginx/nginx.conf`).
- Chaque `map` vaut la valeur de l'en-tête quand la réponse n'en a pas, et une chaîne vide
  quand l'API l'a déjà posé (`api/core.py`, `SECURITY_HEADERS`, les quatre mêmes valeurs) ;
  un `add_header` vide n'est pas envoyé. Sur `/api`, chaque en-tête sort donc une fois.
- `frame-ancestors 'self'` est la seule directive de la politique : elle ne touche à aucun
  script. L'inventaire des scripts en ligne, pour le jour où la politique en couvrira :
  un seul, celui qui pose le thème avant le premier rendu (`frontend/index.html`).

### Les blocs du site qui posent leurs propres `add_header`

Ces blocs n'héritent pas des en-têtes du niveau http : avec le seul extrait de `conf.d`,
`/` et le bundle partaient sans eux, et seul `/api` les avait, de l'API elle-même. Le
déploiement (étape 7, b) inclut donc l'extrait dans le fichier du site, sans personne sur
le serveur :

- `scripts/nginx_site_headers.py` lit chaque fichier de `/etc/nginx/sites-enabled/` comme
  nginx le lit (chaînes entre guillemets, commentaires, `${var}`) et ajoute
  `include /etc/nginx/snippets/literev-headers.conf;` avant le premier `add_header` de chaque
  bloc `server`, `location` ou `if` qui en pose un (directement ou par un fichier qu'il
  inclut) et n'inclut pas encore l'extrait. Il n'écrit rien lui-même.
- Le fichier modifié suit le même chemin que les extraits : copie de sauvegarde hors de
  `sites-enabled` (nginx y lirait tout fichier), écriture à travers le lien vers
  `sites-available`, `nginx -t`, puis `reload` ; sur un refus, le fichier d'avant est remis
  octet pour octet et nginx n'est pas rechargé.
- Un bloc sans `add_header` propre n'est jamais touché : il hérite déjà du niveau http.
  Un bloc qui envoie lui-même l'un des cinq en-têtes ne l'est pas non plus (l'en-tête
  partirait deux fois) : le journal le nomme dans une ligne `NOTE`, à régler à la main.
- Quand chaque bloc a l'extrait, l'étape le dit (`déjà en place`) et ne recharge rien.
  Tant qu'un bloc l'attend (refus de `nginx -t`, bloc en conflit, fichier illisible), le
  journal de chaque déploiement le nomme, fichier et ligne.

### Le proxy que l'API croit

`client_ip` (`api/core.py`) lit l'adresse du client dans `X-Forwarded-For`, au
`TRUSTED_PROXY_HOPS`-ième rang en partant de la fin (1 par défaut : nginx seul devant). La
limite de débit et la provenance d'un scénario en dépendent.

**Ce que le code attend.** Relevé sur le serveur le 31 octobre 2026 : voir « Relevé » plus
bas.

- nginx, sur le `proxy_pass` vers le port 8000 :
  `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` (ou `$remote_addr`) :
  nginx met en dernier l'adresse qu'il voit, la seule que le client ne peut pas écrire. La
  directive peut être dans le bloc, dans un fichier qu'il inclut (le `proxy_params`
  d'Ubuntu la porte), ou à un niveau au-dessus si le bloc ne pose aucun `proxy_set_header`
  (même règle d'héritage qu'`add_header`). Sans elle, nginx relaie l'en-tête du client tel
  quel : qui en envoie un choisit son adresse, et tous les autres arrivent de 127.0.0.1,
  une seule adresse pour la limite de débit (600 requêtes par minute, 30 pour les routes
  coûteuses) ;
- uvicorn n'écoute que sur la boucle locale (`127.0.0.1:8000`) : personne ne l'atteint sans
  passer par nginx, donc personne n'écrit seul le dernier rang de `X-Forwarded-For` ;
- la confiance d'uvicorn limitée à nginx : il ne croit les en-têtes `X-Forwarded-*` que de
  127.0.0.1. C'est déjà sa valeur par défaut, qu'une variable `FORWARDED_ALLOW_IPS`
  élargirait ; `deploy.sh` la fige (plus bas). Elle ne protège pas la limite de débit :
  `client_ip` lit l'en-tête lui-même, et la confiance d'uvicorn ne change que
  `request.client` et le schéma (`X-Forwarded-Proto`). Ce qui la protège, ce sont les deux
  points du dessus.

**Ce que chaque déploiement pose.** Le plan demandait `--forwarded-allow-ips 127.0.0.1` dans
l'unité. uvicorn (comme gunicorn) lit la même valeur dans la variable `FORWARDED_ALLOW_IPS`
quand l'option manque : `deploy.sh`, à l'étape 8 juste avant le redémarrage, écrit l'extrait
`/etc/systemd/system/literev-api.service.d/zz-literev-forwarded.conf` :

```ini
[Service]
Environment=FORWARDED_ALLOW_IPS=127.0.0.1
```

Il ne l'écrit que s'il diffère, puis lance `systemctl daemon-reload` (qui ne redémarre rien) ;
le redémarrage de l'étape l'applique. Sur un échec, l'extrait d'avant est remis, ou retiré
s'il n'existait pas, et le déploiement continue : uvicorn garde la confiance d'avant
(127.0.0.1 sans autre réglage). Cette écriture ne lit ni n'affiche rien de l'unité : ni sa
ligne `ExecStart`, ni son `override.conf`, qui porte des secrets. Préfixé `zz-`, l'extrait
est lu après les autres et l'emporte sur un `Environment=` de l'un d'eux. Deux réglages
l'emporteraient encore : une option `--forwarded-allow-ips` dans `ExecStart` (le journal
l'affiche, valeur comprise), et une ligne `FORWARDED_ALLOW_IPS` du fichier d'environnement
`/etc/literev-api.env` (pour systemd, un `EnvironmentFile=` l'emporte sur un
`Environment=`) : le journal le dit par une `NOTE`, sans en afficher la valeur, et c'est
cette ligne qu'il faut alors retirer.

**Ce que chaque déploiement lit.** `deploy.sh`, à l'étape 8 une fois `/health` revenu, lit
ces trois points sans rien changer et les écrit dans son journal, sous la ligne
`Proxy (lecture seule ...)`, chacun précédé de `OK`, `ATTENTION` ou `NOTE` :

- `nginx :` une ligne par `proxy_pass` vers le port 8000 (direct ou par un `upstream`),
  lue par `scripts/nginx_site_headers.py proxy` depuis `/etc/nginx/nginx.conf`, à travers
  chaque `include` et avec l'héritage de nginx : le fichier et la ligne du `proxy_pass`, et
  ceux de `X-Forwarded-For` et `X-Forwarded-Proto` ;
- `uvicorn :` l'adresse d'écoute du port 8000 (`ss`), les seules options `--host` et
  `--forwarded-allow-ips` de l'unité (`grep -o` sur son `ExecStart`), et la présence, pas la
  valeur, de `FORWARDED_ALLOW_IPS` dans l'environnement du processus, avec un `OK` s'il vaut
  exactement 127.0.0.1 (un compte de `grep -cx`, jamais la ligne).

Le journal de `deploy.yml` est public : rien d'autre n'y part, ni l'unité, ni son
environnement, ni une autre directive de nginx. Pour lire les mêmes points hors d'un
déploiement, sur le serveur, sans afficher l'unité entière (son fichier `override.conf`
porte des secrets) :

```bash
/opt/literev-api/.venv/bin/python3 -I /opt/literev-api/scripts/nginx_site_headers.py proxy /etc/nginx/nginx.conf
ss -ltn 'sport = :8000'                      # attendu : 127.0.0.1:8000, pas 0.0.0.0
systemctl show literev-api -p ExecStart --value | grep -o -- '--host[= ][^ ;]*\|--forwarded-allow-ips[= ][^ ;]*'
tr '\0' '\n' < /proc/$(systemctl show literev-api -p MainPID --value)/environ | grep -cx 'FORWARDED_ALLOW_IPS=127\.0\.0\.1'   # attendu : 1
```

**L'adresse d'écoute, posée aussi à chaque déploiement.** Le relevé du 31 octobre 2026 a lu
`--host 0.0.0.0` dans l'unité, avec ufw inactif et le pare-feu en `ACCEPT` : l'API
répondait sur le port 8000 de l'adresse publique, en HTTP clair, sans TLS, sans les en-têtes
de nginx ni sa limite d'envoi, et le client y écrivait lui-même le dernier rang de
`X-Forwarded-For`. L'option `--host` d'`ExecStart` l'emporte sur toute variable : `deploy.sh`,
à l'étape 8 juste après l'extrait et avant le redémarrage (bloc `api_unit_host`), change ce
seul mot dans les fichiers de l'unité que systemd nomme (`FragmentPath`, `DropInPaths`) :
`--host 0.0.0.0` (ou `--host=0.0.0.0`) devient `--host 127.0.0.1`, par `sed -i` avec une copie
dans le même dossier, aux mêmes droits (l'`override.conf` porte des secrets : sa copie ne
quitte pas le dossier). Rien de ces fichiers n'est affiché que leur chemin. Puis
`systemctl daemon-reload` et une relecture de l'`ExecStart` en vigueur : s'il ne dit pas
`--host 127.0.0.1`, les fichiers d'avant sont remis et le journal le dit par un
`AVERTISSEMENT`. Une autre adresse est laissée telle quelle et nommée par une `NOTE` ; sans
`--host`, uvicorn écoute déjà sur 127.0.0.1. nginx atteint l'API par `127.0.0.1:8000`, le
déploiement et les scripts du serveur par `localhost:8000` : rien d'autre n'a besoin du port.
Pour y revenir à la main (un outil qui l'appellerait de l'extérieur), il faudrait retirer ce
bloc de `deploy.sh` : sinon le déploiement suivant le ramène à la boucle locale.

Rien n'est plus à poser à la main dans l'unité : l'extrait de l'étape 8 tient lieu de
`--forwarded-allow-ips 127.0.0.1`, et le bloc `api_unit_host` de `--host 127.0.0.1`.

**Relevé : le seul point de WP-15 qui reste à faire sur le serveur.** Les directives ne se
lisent que là, et ce document ne peut donc les porter qu'après le premier déploiement qui
fait cette lecture. Une fois WP-15 fusionné, recopier ici, depuis le journal de ce
déploiement (étape « Deploy via SSH » de `deploy.yml`), la ligne `unité :` de l'étape 8 et
les lignes `nginx :` et `uvicorn :` qui suivent `Proxy (lecture seule ...)`, avec la date et
le commit. Une ligne `ATTENTION` se règle avant tout le reste (le site pour
`X-Forwarded-For`, l'unité pour l'adresse d'écoute), hors présentation.

Relevé du 31 octobre 2026, déploiement de `2de08c8` (#431), à l'étape 8 :

```text
  OK - unité : FORWARDED_ALLOW_IPS=127.0.0.1 posé (/etc/systemd/system/literev-api.service.d/zz-literev-forwarded.conf), daemon-reload fait
  Proxy (lecture seule ; docs/INFRASTRUCTURE.md, « Le proxy que l'API croit ») :
    nginx : OK - /etc/nginx/sites-enabled/literev-frontend:31 location /api/ : proxy_pass http://127.0.0.1:8000/ ; X-Forwarded-For $proxy_add_x_forwarded_for (/etc/nginx/sites-enabled/literev-frontend:35) ; X-Forwarded-Proto $scheme (/etc/nginx/sites-enabled/literev-frontend:36)
    nginx : OK - /etc/nginx/sites-enabled/literev-frontend:42 location = /search : proxy_pass http://127.0.0.1:8000/search ; X-Forwarded-For $proxy_add_x_forwarded_for (/etc/nginx/sites-enabled/literev-frontend:46) ; X-Forwarded-Proto $scheme (/etc/nginx/sites-enabled/literev-frontend:47)
    nginx : OK - /etc/nginx/sites-enabled/literev-frontend:53 location = /documents : proxy_pass http://127.0.0.1:8000/documents ; X-Forwarded-For $proxy_add_x_forwarded_for (/etc/nginx/sites-enabled/literev-frontend:57) ; X-Forwarded-Proto $scheme (/etc/nginx/sites-enabled/literev-frontend:58)
    nginx : OK - /etc/nginx/sites-enabled/literev-frontend:61 location = /chunks : proxy_pass http://127.0.0.1:8000/chunks ; X-Forwarded-For $proxy_add_x_forwarded_for (/etc/nginx/sites-enabled/literev-frontend:65) ; X-Forwarded-Proto $scheme (/etc/nginx/sites-enabled/literev-frontend:66)
    nginx : ATTENTION - /etc/nginx/sites-enabled/literev-frontend:69 location = /health : proxy_pass http://127.0.0.1:8000/health ; X-Forwarded-For non posé : nginx relaie celui du client tel quel, une adresse qu'il choisit, ou aucun, et tous les visiteurs partagent alors une seule limite de débit ; X-Forwarded-Proto non posé
    nginx : ATTENTION - /etc/nginx/sites-enabled/literev-frontend:72 location = /embed-info : proxy_pass http://127.0.0.1:8000/embed-info ; X-Forwarded-For non posé : nginx relaie celui du client tel quel, une adresse qu'il choisit, ou aucun, et tous les visiteurs partagent alors une seule limite de débit ; X-Forwarded-Proto non posé
    uvicorn : ATTENTION - écoute sur 0.0.0.0:8000 : joignable sans nginx si le pare-feu laisse
    passer le port 8000, et le client y écrit lui-même le dernier rang de X-Forwarded-For
    uvicorn : options de l'unité : --host 0.0.0.0
    uvicorn : OK - FORWARDED_ALLOW_IPS=127.0.0.1 : il ne croit X-Forwarded-* que de nginx
```

Le même jour, sur le serveur : ufw inactif, politique `INPUT` en `ACCEPT`, et `/health`
répondait 200 sur le port 8000 de l'adresse publique. La ligne `uvicorn : ATTENTION` est
réglée par le bloc `api_unit_host` (plus haut) dès le déploiement qui le porte ; le relevé
suivant doit lire `uvicorn : OK - écoute sur 127.0.0.1:8000 seulement` et
`options de l'unité : --host 127.0.0.1`. Les deux lignes `nginx : ATTENTION` restent : les
blocs `location = /health` et `location = /embed-info` du site ne posent ni
`X-Forwarded-For` ni `X-Forwarded-Proto`. Les régler dans le site, hors présentation, en
ajoutant à chacun les deux `proxy_set_header` des autres blocs (ou `include proxy_params;`).

**Mise à jour du 3 novembre 2026** (détail et retour arrière : `docs/ops-runbook.md`, section 25).
Les deux lignes `nginx : ATTENTION` sont réglées : `location = /health` et `location = /embed-info`
posent désormais `X-Real-IP`, `X-Forwarded-For` et `X-Forwarded-Proto` comme les autres blocs.
ufw est actif (entrées refusées par défaut, 22, 80 et 443 ouverts, sorties permises), SSH
n'accepte plus que les clés (`/etc/ssh/sshd_config.d/10-literev-keys-only.conf`) ; depuis le
29 décembre 2026, un pare-feu Hetzner, posé dans la console, limite en plus qui atteint le
port 22 de `literev-db-01`, et ses règles ne se lisent que là (`docs/ops-runbook.md`,
section 41), les paquets
d'apprentissage automatique que rien n'importait (torch, CUDA, transformers) ont quitté le venv,
la base est sauvegardée chaque nuit à 02:30 UTC (`scripts/literev_backup.sh`, unités
`scripts/systemd/literev-backup.*`) et la revue vivante de minuit tourne avec l'interpréteur du
venv (elle échouait depuis au moins le 1er novembre avec le `python3` du système).

### CORS

Le navigateur appelle l'API sur l'origine du site (`/api`), sans CORS. La liste ne sert
qu'à une page servie d'une autre origine : `FRONTEND_URL` (par défaut
`https://literev-scenario.com`, plusieurs origines séparées par des virgules). Les origines
locales (`http://localhost` et `http://127.0.0.1`, tout port) n'y entrent qu'avec
`CORS_DEV_ORIGINS=1`, jamais en production ; `npm run dev` et `vite preview` n'en ont pas
besoin, ils relaient `/api` eux-mêmes.

### Vérifier depuis n'importe où

Toutes les vérifications ci-dessous se passent de clé, sauf celle de la compression de l'API :
toute route sauf `/health` répond 401 sans clé (depuis le 31 octobre 2026), et ce 401, comme
le `/health` anonyme, pèse moins de 1 024 octets (`GZIP_MINIMUM_SIZE`, `gzip_min_length`) : il
n'est jamais compressé. Elle prend donc une clé dans `KEY` : une clé d'utilisateur qui voit
quelques scénarios suffit, tant que la liste dépasse ces 1 024 octets.

```bash
# Compression : l'API (GET, pas -I : une route GET de l'API répond 405 à HEAD), avec la clé, et le bundle
curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' -H "X-API-Key: $KEY" https://literev-scenario.com/api/user-scenarios | grep -i '^content-encoding'
JS=$(curl -s https://literev-scenario.com/ | grep -o 'assets/index-[^"]*\.js' | head -1)
curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' "https://literev-scenario.com/$JS" | grep -i '^content-encoding'
# En-têtes et version de nginx, sur la page et sur le bundle (deux blocs location distincts :
# chacun doit avoir les cinq, une fois chacun)
curl -sI https://literev-scenario.com/ | grep -i '^server\|^strict-transport\|^x-content-type\|^x-frame\|^referrer-policy\|^content-security'
curl -sI "https://literev-scenario.com/$JS" | grep -i '^strict-transport\|^x-content-type\|^x-frame\|^referrer-policy\|^content-security'
```

## Stack

- **Backend** : FastAPI + SQLAlchemy + pgvector (Python 3.10)
- **Frontend** : React 19 + Vite 8 + Tailwind 3 + TypeScript
- **DB** : PostgreSQL 14 + pgvector
- **Web** : Nginx (reverse proxy + static files)
- **Embeddings** : OpenAI `text-embedding-3-small`
- **LLM (chat)** : OpenAI par défaut, ou Claude (Anthropic) quand le panneau d'administration le
  choisit (`LLM_PROVIDER`, `claude_provider.py`, voir docs/ops-runbook.md, section 10b) ; les
  embeddings restent chez OpenAI

## Tables DB

Le code crée 74 tables : `schema.sql`, le DDL de démarrage (`api/schema_boot.py`) et quelques
modules. La liste, avec le fichier qui crée chacune : `docs/ARCHITECTURE.md`, section 3
(« Schema note »). Les plus lues : `literature_document` (une ligne par article de la
bibliothèque partagée), `document_chunk` (les morceaux de texte et leurs embeddings),
`article_scenarios` (le lien entre un article et un scénario, son score et la décision de
relecture), `user_scenarios` et `scenario_settings`.

## Structure du dépôt

Le déploiement copie tout le dépôt dans `/opt/literev-api/` (`git pull`), donc le
chemin d'un fichier `.py` dans le dépôt = son chemin sur le serveur.

| Emplacement | Contenu | Règle |
|-------------|---------|-------|
| `api/` | Le backend : un module par domaine, dans l'ordre de `api.MODULES` (`docs/ARCHITECTURE.md`, section 5). `main.py` n'est que le point d'entrée (`uvicorn main:app`). | - |
| **racine** (`/opt/literev-api/*.py`) | Modules **importés par l'API** (`main.py`, `env_files.py`, `llm_usage.py`, `runtime_settings.py`, `claude_provider.py`, `lexical_search.py`, `data_connectors.py`, `model_trainer.py`, `model_export.py`, `outcome_templates.py`, `seir_model.py`, `meta_analysis.py`, `reliefweb_source.py`, `demo_seed.py`) **+** scripts câblés au runtime ou au cron (ci-dessous) | Ne PAS déplacer : cela casserait un `import`, un `subprocess`, ou une tâche cron. |
| `scripts/` | Outils **manuels / hors-ligne** (backfills, maintenance, mesures, sauvegarde), lancés à la main (`.venv/bin/python scripts/<x>.py …`), **et** quelques scripts que l'outillage appelle : `check_health.py` (test de fumée du déploiement), `nginx_site_headers.py` (`deploy.sh`), `ssh_to_server.sh` (les workflows), `smoke_e2e.py` et `check_skips.py` (la CI), `literev_backup.sh` (la sauvegarde de nuit, installé comme `/usr/local/sbin/literev-backup.sh`, unités dans `scripts/systemd/`). | Aucun n'est importé par l'API ; un script que l'outillage appelle ne se déplace qu'avec son appelant. |
| `scripts/archive/` | Backfills et opérations de maintenance historiques (one-shot déjà exécutés, `MAINTENANCE_OPS.md`). | Conservés pour référence, non maintenus. |
| `tools/` | Scripts de **diagnostic / vérification** des sources (voir en-têtes). Lancés sous le venv : `.venv/bin/python tools/<x>.py`. | - |
| `tests/` | Suite `pytest` : tests purs et tests d'intégration sur la base de `DB_URL` (qui suppriment et recréent des tables : jamais une base dont les données comptent). | - |
| `alembic/` | Migrations de schéma historiques ; le DDL de démarrage garantit le schéma. | - |

### Pourquoi certains scripts restent à la racine (câblage serveur)

Déplacer ces fichiers casserait une invocation *invisible depuis le code applicatif* :

- **`living_review_scheduler.py`** - (1) importé par `api/living_review.py` (l'état de la revue vivante) et lancé par lui en processus détaché, au chemin `Path(__file__).resolve().parent.parent / "living_review_scheduler.py"` (la racine du dépôt) ; (2) importé et lancé chaque jour à minuit (heure de Genève) par le worker de l'API (`api/scheduled_jobs.py`) ; l'ancienne tâche **cron** de minuit est à retirer juste après le déploiement : tant qu'elle reste, elle et le worker peuvent interroger PubMed la même nuit (`docs/ops-runbook.md`, section 30).
- **`embed_corpus.py`** - la même ligne de cron, après la revue vivante, à retirer avec elle. Il calcule l'embedding de tous les morceaux qui n'ont pas encore de vecteur, quel que soit le projet : l'option `--project gesica` qu'il reçoit n'est pas lue. Le worker de l'API fait déjà ce travail toutes les 30 s (audit A7-41).

> Pour déplacer l'un d'eux plus tard : mettre à jour **en même temps** le `crontab` du serveur et/ou le chemin dans `api/living_review.py`, sinon la fonction concernée échoue silencieusement.
