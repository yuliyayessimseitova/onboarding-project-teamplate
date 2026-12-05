#!/bin/bash
# Демо-видео «Добро пожаловать в NOVA Demo» (этап 05): 12 секунд, без звука, только язык-нейтральные
# надписи; смысл — в субтитрах static/learning/welcome.{ru,kk,en}.vtt. Воспроизводимо: ffmpeg + DejaVu.
set -euo pipefail
cd "$(dirname "$0")/.."
FONT=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf
OUT=static/learning
seg() {  # цвет фона, надпись, файл
  ffmpeg -loglevel error -y -f lavfi -i "color=c=$1:s=640x360:d=4:r=24" \
    -vf "drawtext=fontfile=$FONT:text='NOVA Demo':fontcolor=0x214A65:fontsize=48:x=(w-text_w)/2:y=110,drawtext=fontfile=$FONT:text='$2':fontcolor=0x214A65:fontsize=64:x=(w-text_w)/2:y=200:alpha='min(1,t/1)'" \
    -pix_fmt yuv420p "$3"
}
TMP=$(mktemp -d)
seg 0x9BD5F5 "1 / 3" "$TMP/a.mp4"
seg 0xFFD66B "2 / 3" "$TMP/b.mp4"
seg 0xF5EDDF "3 / 3" "$TMP/c.mp4"
printf "file '%s'\n" "$TMP/a.mp4" "$TMP/b.mp4" "$TMP/c.mp4" > "$TMP/list.txt"
ffmpeg -loglevel error -y -f concat -safe 0 -i "$TMP/list.txt" -c:v libx264 -crf 30 -preset slow -movflags +faststart -an "$OUT/welcome.mp4"
ffmpeg -loglevel error -y -i "$OUT/welcome.mp4" -c:v libvpx-vp9 -b:v 0 -crf 40 -an "$OUT/welcome.webm"
rm -rf "$TMP"
ls -l "$OUT"/welcome.*
