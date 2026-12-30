#!/bin/bash
# Sets Klippo's GNOME keyboard shortcuts. setup-local.sh runs this too; run it alone on a computer
# that uses a model server elsewhere, or only the mask and restore shortcuts.
#
#   Ctrl+Alt+G  correct (fix)          Ctrl+Alt+M  mask sensitive data
#   Ctrl+Alt+F  formal                 Ctrl+Alt+R  restore the original values
#
# The commands run with GDK_BACKEND=x11, because on Wayland a background script cannot read the
# clipboard otherwise. Set KLIPPO_URL (and KLIPPO_MODEL) before running this to use a model server
# on another computer; the shortcuts then pass it to klippo.py.
#
# Undo: delete the Klippo shortcuts in GNOME Settings → Keyboard → Custom Shortcuts.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
KLIPPO=$HERE/klippo.py
# Use the system gsettings: a copy from Anaconda or another environment earlier in PATH may have
# no dconf backend and silently write to a file that GNOME never reads.
G=/usr/bin/gsettings
BASE=org.gnome.settings-daemon.plugins.media-keys
P=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings
ENV="GDK_BACKEND=x11${KLIPPO_URL:+ KLIPPO_URL=$KLIPPO_URL}${KLIPPO_MODEL:+ KLIPPO_MODEL=$KLIPPO_MODEL}"
CMD="env $ENV /usr/bin/python3 $KLIPPO"

#        path            name                key                command
SHORTCUTS=(
  "klippo/"          "Klippo: correct"   "<Control><Alt>g"  "fix"
  "klippo-formal/"   "Klippo: formal"    "<Control><Alt>f"  "formal"
  "klippo-mask/"     "Klippo: mask"      "<Control><Alt>m"  "mask"
  "klippo-restore/"  "Klippo: restore"   "<Control><Alt>r"  "restore"
)
PATHS=()
for ((i = 0; i < ${#SHORTCUTS[@]}; i += 4)); do PATHS+=("$P/${SHORTCUTS[i]}"); done

# Add the shortcuts to the existing list, keeping any other custom shortcuts.
LIST=$($G get $BASE custom-keybindings | /usr/bin/python3 -c '
import ast, sys
current = ast.literal_eval(sys.stdin.read().strip().removeprefix("@as "))
print([p for p in current if p not in sys.argv[1:]] + sys.argv[1:])' "${PATHS[@]}")
$G set $BASE custom-keybindings "$LIST"
for ((i = 0; i < ${#SHORTCUTS[@]}; i += 4)); do
  KEY=$BASE.custom-keybinding:$P/${SHORTCUTS[i]}
  $G set "$KEY" name "${SHORTCUTS[i + 1]}"
  $G set "$KEY" command "$CMD ${SHORTCUTS[i + 3]}"
  $G set "$KEY" binding "${SHORTCUTS[i + 2]}"
done
echo "Ctrl+Alt+G -> fix, Ctrl+Alt+F -> formal, Ctrl+Alt+M -> mask, Ctrl+Alt+R -> restore"
