#!/bin/sh
# Windows 10 guest for the lab: the client of the PoC in QEMU, installed without interaction.
# usage: vm.sh install | run | down | stop | monitor <command> | snap | screen [file.png]
#   install  boot the evaluation DVD with the answer-file disc (wipes the guest disk)
#   run      boot from disk, or resume the "ready" snapshot when it exists (FRESH=1 forces a boot)
#   down     ask the guest to shut down (ACPI) and wait until the emulator exits
#   stop     end the emulator at once, like pulling the plug
#   snap     save the running state as the snapshot "ready"
#   screen   capture the guest display to a PNG
# Environment:
#   NCS_QEMU_ROOT  directory for the image, the disk and the sockets
#                  (default ~/.cache/ncs_minacraft_rce/qemu); put win10-ltsc-eval.iso there
#   ACCEL          kvm or tcg (default: kvm when /dev/kvm is usable, else tcg)
#   CPUS, MEM      defaults 8 and 8G
#   CPUMODEL       guest CPU model for tcg (default Nehalem)
#   TCGTHREAD      multi or single for tcg (default multi)
#   VM_DISPLAY     start the window on a private Xvfb display (for example :96); unset: current display
LAB=$(cd "$(dirname "$0")" && pwd)
ROOT=${NCS_QEMU_ROOT:-$HOME/.cache/ncs_minacraft_rce/qemu}
SIZE=1600x900
CPUS=${CPUS:-8}
MEM=${MEM:-8G}
mkdir -p $ROOT
if [ -e /dev/kvm ] && [ -w /dev/kvm ]; then ACCEL=${ACCEL:-kvm}; else ACCEL=${ACCEL:-tcg}; fi
if [ "$ACCEL" = "kvm" ]; then
  MACHINE="-accel kvm -cpu host"
else
  MACHINE="-accel tcg,thread=${TCGTHREAD:-multi},tb-size=2048 -cpu ${CPUMODEL:-Nehalem}"
fi
export SDL_VIDEODRIVER=x11 SDL_VIDEO_WINDOW_POS=0,0

mon() {
  printf '%s\n' "$1" | python3 -c 'import socket,sys,time; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(sys.stdin.buffer.read()); time.sleep(2.5); print(s.recv(200000).decode(errors="replace"))' $ROOT/monitor.sock
}

case "$1" in
  install) BOOT=d ;;
  run)     BOOT=c
           if [ "$FRESH" != "1" ] && qemu-img snapshot -l $ROOT/win10.qcow2 2>/dev/null | grep -q ready; then EXTRA="-loadvm ready"; fi ;;
  down)
    [ -S $ROOT/monitor.sock ] && printf 'system_powerdown\n' | python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(sys.stdin.buffer.read()); s.close()' $ROOT/monitor.sock
    for _ in $(seq 1 90); do pgrep -f "[q]emu-system-x86_64 -name ncs-qemu-win" >/dev/null || break; sleep 2; done
    echo "guest shut down"; exit 0 ;;
  stop)
    [ -S $ROOT/monitor.sock ] && printf 'quit\n' | python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(sys.stdin.buffer.read()); s.close()' $ROOT/monitor.sock
    sleep 3; pgrep -f "[q]emu-system-x86_64 -name ncs-qemu-win" >/dev/null && pkill -f "[q]emu-system-x86_64 -name ncs-qemu-win"
    echo "stopped"; exit 0 ;;
  monitor) mon "$2"; exit 0 ;;
  snap)    mon "savevm ready"; exit 0 ;;
  screen)  out=${2:-$ROOT/screen.png}; mon "screendump $ROOT/screen.ppm" >/dev/null; ffmpeg -hide_banner -loglevel error -y -i $ROOT/screen.ppm "$out"; echo "$out"; exit 0 ;;
  *) echo "usage: $0 install | run | down | stop | monitor <command> | snap | screen [file.png]"; exit 2 ;;
esac

if [ -n "$VM_DISPLAY" ]; then
  pgrep -f "Xvfb $VM_DISPLAY" >/dev/null || { setsid nohup Xvfb $VM_DISPLAY -screen 0 ${SIZE}x24 +extension GLX > $ROOT/xvfb.log 2>&1 & }
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    ffmpeg -hide_banner -loglevel error -f x11grab -video_size 16x16 -i $VM_DISPLAY -frames:v 1 -f null - >/dev/null 2>&1 && break
    sleep 1
  done
  export DISPLAY=$VM_DISPLAY
fi
[ -f $ROOT/win10.qcow2 ] || qemu-img create -f qcow2 $ROOT/win10.qcow2 48G
if [ ! -f $ROOT/unattend.iso ]; then
  xorriso -as mkisofs -quiet -o $ROOT/unattend.iso -J -r -V UNATTEND \
    $LAB/autounattend.xml $LAB/guest-service.ps1 $LAB/lab-service.xml
fi
setsid nohup qemu-system-x86_64 -name ncs-qemu-win \
  -machine q35 $MACHINE -smp $CPUS -m $MEM -rtc base=2021-11-01T12:00:00 \
  -drive file=$ROOT/win10.qcow2,if=none,id=os -device ide-hd,bus=ide.0,drive=os \
  -drive file=$ROOT/win10-ltsc-eval.iso,media=cdrom,if=none,id=cd0 -device ide-cd,bus=ide.1,drive=cd0 \
  -drive file=$ROOT/unattend.iso,media=cdrom,if=none,id=cd1 -device ide-cd,bus=ide.2,drive=cd1 \
  ${EXTRA:-} \
  -netdev user,id=n0 -device e1000,netdev=n0 \
  -device VGA,edid=on,xres=1600,yres=900 \
  -display sdl,gl=off -boot $BOOT \
  -monitor unix:$ROOT/monitor.sock,server,nowait \
  > $ROOT/qemu.log 2>&1 < /dev/null &
sleep 5
echo "qemu pid(s): $(pgrep -f '[q]emu-system-x86_64 -name ncs-qemu-win' | tr '\n' ' ')"
tail -3 $ROOT/qemu.log
# SDL centres the window as if the display were larger than it is: put it to the origin, so that a recording shows all of it.
if [ -n "$VM_DISPLAY" ] && command -v xdotool >/dev/null; then
  window=
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    window=$(xdotool search --name 'ncs-qemu-win-0' 2>/dev/null | head -1)
    [ -n "$window" ] && break
    sleep 1
  done
  [ -n "$window" ] && xdotool windowmove "$window" 0 0 windowraise "$window" 2>/dev/null
fi
