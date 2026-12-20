#!/bin/bash
# Puts the demo video on the site, on the server: run by the "publish" job of the Demo video
# workflow (.github/workflows/demo-video.yml), which sends this script as the command and a
# tar.gz of the six files (literev-demo-{en,fr}.{mp4,vtt,jpg}) on stdin.
#
# 1. The six files go to $DEMO_PUBLISHED (/var/lib/literev-demo), checked, then swapped in by
#    one rename: deploy.sh copies them over the build's on every deploy, so a deploy keeps the
#    video filmed after the one before instead of the older one committed in docs/demo/.
# 2. They replace the site's copies under $NGINX_ROOT/demo/, each by one rename (a visitor
#    loading the video meanwhile gets the old file or the new one, never half of one).
#    nginx serves them through the `location ^~ /demo/` deploy.sh writes (step 7 d):
#    `Cache-Control: no-cache`, revalidated by the ETag that each rename changes, and the
#    subtitles as text/vtt (nginx's own mime.types has no vtt: application/octet-stream).
#
# DEMO_PUBLISHED and NGINX_ROOT can be changed for the tests. Prints no secret.
set -euo pipefail

DEMO_PUBLISHED="${DEMO_PUBLISHED:-/var/lib/literev-demo}"
NGINX_ROOT="${NGINX_ROOT:-/var/www/literev-frontend}"
FILES="literev-demo-en.mp4 literev-demo-en.vtt literev-demo-en.jpg literev-demo-fr.mp4 literev-demo-fr.vtt literev-demo-fr.jpg"

parent=$(dirname "$DEMO_PUBLISHED")
mkdir -p "$parent"
# Next to the target, on the same file system: the swap below is a rename.
incoming=$(mktemp -d "$DEMO_PUBLISHED.incoming.XXXXXX")
trap 'rm -rf "$incoming"' EXIT
tar -C "$incoming" -xzf - $FILES
for f in $FILES; do
  if [ ! -s "$incoming/$f" ]; then echo "ÉCHEC - $f manque ou est vide : rien n'est publié"; exit 1; fi
done
chmod 755 "$incoming"
chmod 644 "$incoming"/*

rm -rf "$DEMO_PUBLISHED.old"
if [ -d "$DEMO_PUBLISHED" ]; then mv "$DEMO_PUBLISHED" "$DEMO_PUBLISHED.old"; fi
mv "$incoming" "$DEMO_PUBLISHED"
trap - EXIT
rm -rf "$DEMO_PUBLISHED.old"
echo "vidéo de démo gardée dans $DEMO_PUBLISHED : $(cd "$DEMO_PUBLISHED" && ls | tr '\n' ' ')"

if [ -d "$NGINX_ROOT" ]; then
  mkdir -p "$NGINX_ROOT/demo"
  for f in $FILES; do
    cp "$DEMO_PUBLISHED/$f" "$NGINX_ROOT/demo/.$f.new"
    mv -f "$NGINX_ROOT/demo/.$f.new" "$NGINX_ROOT/demo/$f"
  done
  echo "le site sert la nouvelle vidéo ($NGINX_ROOT/demo/)"
else
  echo "NOTE - $NGINX_ROOT n'existe pas : le prochain déploiement servira la vidéo"
fi
