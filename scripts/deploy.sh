#!/bin/sh
# Put a commit on the server and start it: scripts/deploy.sh user@host [commit]
# The previous version stays in /opt/radar/releases; "rollback" as the commit returns to it.
set -eu
host=$1
want=${2:-HEAD}
if [ "$want" != rollback ]; then
    sha=$(git rev-parse "$want^{commit}")
    git archive "$sha" | ssh "$host" "set -eu; d=/opt/radar/releases/$sha; [ -d \$d ] && { cat >/dev/null; exit; }; rm -rf \$d.new; mkdir -p \$d.new; tar -x -C \$d.new; mv \$d.new \$d"
else
    sha=rollback
fi
ssh "$host" "SHA=$sha sh -s" <<'REMOTE'
set -eu
root=/opt/radar
id radar >/dev/null 2>&1 || useradd --system --home-dir /var/lib/radar --shell /usr/sbin/nologin radar
install -d -o radar -g radar -m 700 /var/lib/radar /var/lib/radar/backup
install -d -o radar -g radar $root/horizon
install -d -o root -g radar -m 750 /etc/radar
for file in collect bot; do [ -f /etc/radar/$file.env ] || { echo "Нет /etc/radar/$file.env"; exit 1; }; done
[ "$SHA" = rollback ] && SHA=$(cat $root/previous)
release=$root/releases/$SHA
[ -d "$release" ]
[ -x $root/tools/bin/uv ] || { python3 -m venv $root/tools; $root/tools/bin/pip -q install uv==0.13.8; }
as() { runuser -u radar -- env HOME=/var/lib/radar PATH=$root/tools/bin:/usr/bin:/bin RADAR_HORIZON_ROOT=$root/horizon "$@"; }
cd "$release"
as python3 scripts/build_horizon.py >/dev/null
systemctl stop radar-bot radar-collect 2>/dev/null || true
db=/var/lib/radar/radar.db
command=init
if [ -f $db ]; then
    command=apply
    as python3 -m radar.service --db $db backup --to /var/lib/radar/backup/before-$(date +%Y%m%d-%H%M%S).db
fi
as sh -c "set -a; . /etc/radar/collect.env; exec python3 -m radar.service --db $db $command --config config/radar.json --external"
now=$(readlink $root/current 2>/dev/null || true)
[ -z "$now" ] || [ "$now" = "$release" ] || basename "$now" > $root/previous
ln -sfn "$release" $root/current
cp deploy/radar-*.service deploy/radar-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q radar-collect radar-bot radar-backup.timer
systemctl restart radar-collect radar-bot radar-backup.timer
sleep 8
systemctl is-active radar-collect radar-bot
# Three versions are enough to go back.
ls -1dt $root/releases/* | tail -n +4 | while read -r old; do
    [ "$old" = "$release" ] || [ "$(basename "$old")" = "$(cat $root/previous 2>/dev/null)" ] || rm -rf "$old"
done
echo "Работает $SHA"
REMOTE
