#!/usr/bin/env bash
# Read-only inventory of video capabilities on the RDK X5 (for Video Streams design).
# Changes nothing. Run from the PC:  ssh sunrise@<RDK-IP> 'bash -s' < scripts/probe_video.sh
section() { printf '\n=== %s\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1 && echo "yes: $(command -v "$1")" || echo "no"; }

section "system"
uname -srm; . /etc/os-release && echo "$PRETTY_NAME"
section "video devices"
ls -l /dev/video* 2>/dev/null || echo "none"
command -v v4l2-ctl >/dev/null && v4l2-ctl --list-devices 2>/dev/null | head -40
section "tools"
for t in gst-launch-1.0 gst-inspect-1.0 ffmpeg v4l2-ctl mediamtx; do echo "$t: $(have "$t")"; done
section "gstreamer plugins (h264/rtsp/v4l2/rtp/hw)"
command -v gst-inspect-1.0 >/dev/null && gst-inspect-1.0 2>/dev/null \
    | grep -iE 'x264|openh264|h264|rtsp|v4l2|rtp|omx|hobot|vpu|appsrc|udpsink' | head -40
section "packages"
dpkg -l 2>/dev/null | awk '/^ii/{print $2, $3}' \
    | grep -iE 'gstreamer|gst-rtsp|ffmpeg|libav|x264|hobot|tros-.*(codec|rtsp|cam|websocket|image)|spdev|srcampy|python3-gi|libgirepository' | head -60
section "TROS packages (codec/rtsp/camera)"
ls /opt/tros/humble/share 2>/dev/null | grep -iE 'codec|rtsp|mipi|usb_cam|websocket|image|hbm' || echo "no /opt/tros/humble"
section "python modules"
for m in hobot_vio hobot_vio.libsrcampy hobot_spdev gi cv2 numpy; do
    /usr/bin/python3 -c "import $m" 2>/dev/null && echo "$m: yes" || echo "$m: no"
done
/usr/bin/python3 -c "import gi; gi.require_version('GstRtspServer','1.0'); from gi.repository import GstRtspServer" 2>/dev/null \
    && echo "GstRtspServer (python): yes" || echo "GstRtspServer (python): no"
section "camera service"
systemctl --user is-active rdk-camera.service 2>/dev/null
section "encoder devices"
ls /dev | grep -iE 'vpu|venc|hobot|codec|jpu' | head
section "free space / memory"
df -h / | tail -1; free -m | head -2
