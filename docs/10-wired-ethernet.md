# 10: Moving gelkube to wired Ethernet

**Date:** 2026-12-02
**Status:** ✅ Done
**Phase:** 2 (Foundation)

> **How to read this doc:** every step has the same four parts: **Why**, **Commands**, **What it does** and **What happened**.

## Goal

Move gelkube from Wi-Fi to a USB Ethernet adapter **without changing its address**, `192.168.0.110`. Everything points at that address: the whole house's DNS (AdGuard Home), the ESP32 dashboard, the TV's Jellyfin, k3s's LoadBalancer Services. If the address stays, nothing else has to change. Wi-Fi stays connected as a backup.

### Key ideas, explained like you're 5

| Term | Simple picture | What it really is |
|---|---|---|
| Route metric | "Which road do I take?" Lower number wins | The cost Linux gives each default route; the lowest one carries traffic |
| netplan | The network settings file | Ubuntu's YAML network config in `/etc/netplan/`, applied by systemd-networkd |
| `netplan try` | Try it on with a 2-minute undo | Applies the change and rolls it back after 120 s unless you press Enter |
| DHCP pool | The modem's stack of numbers to hand out | The range the modem gives to devices automatically |
| Static address | A house number you painted on yourself | An address the device sets itself, instead of asking the modem |

---

## Step 1: Find the adapter

**Commands** (on gelkube, over SSH from the desktop to `192.168.0.110`):
```bash
ip -br link
ip -br addr
sudo grep -v -i password /etc/netplan/*.yaml
```

**What it does:** lists the network cards and their addresses, and shows the netplan files with the Wi-Fi password line removed.

**What happened:**
```
wlp0s20f3        UP   08:9d:f4:fe:20:ae
enx00e04c502f70  UP   00:e0:4c:50:2f:70
wlp0s20f3        UP   192.168.0.110/24 metric 600
enx00e04c502f70  UP   192.168.0.103/24 metric 1024
```
- The adapter is **`enx00e04c502f70`** (`enx` + its MAC address, Linux's name for USB network adapters), MAC **`00:e0:4c:50:2f:70`**.
- It had already picked up an address on its own (`.103`), but Linux prefers the **lowest metric**, and Wi-Fi's was **600** vs the cable's **1024**.
- Netplan files: `00-installer-config.yaml` (`usb0`, a leftover from installing over phone tethering) and `70-netplan-set.yaml` (Wi-Fi `goose`). The cable wasn't in either, so it got the generic fallback metric.

## Step 2: Make the cable the preferred path

**Commands:**
```bash
sudo tee /etc/netplan/60-ethernet.yaml > /dev/null <<'EOF2'
network:
  version: 2
  ethernets:
    enx00e04c502f70:
      dhcp4: true
      dhcp4-overrides:
        route-metric: 100
      optional: true
EOF2
sudo chmod 600 /etc/netplan/60-ethernet.yaml
sudo netplan try
ip route get 1.1.1.1
```

**What it does:** gives the cable route metric 100 (beats Wi-Fi's 600). `optional: true` means boot doesn't wait if it's unplugged. `netplan try` would undo itself if the connection broke.

**What happened:** `1.1.1.1 via 192.168.0.1 dev enx00e04c502f70 src 192.168.0.104`: traffic went over the cable, which got a fresh lease (`.104`).

## Step 3: Moving `.110` to the cable (the bumpy part)

**What I tried first:** turn off gelkube's Wi-Fi (`sudo networkctl down wlp0s20f3`) to free `.110`, then move the modem's DHCP reservation from the Wi-Fi MAC to the cable's MAC.

**What happened:** the modem said *"This IP address is already used"*, and kept saying it hours later. Meanwhile **nobody had `.110`, so the house had no DNS**.

**Quick fix:** gave the cable `.110` as a **static** address alongside its DHCP one, so the house came back within seconds:
```yaml
      addresses:
        - 192.168.0.110/24
```

**Found along the way: the DNS snake again.** gelkube's own DHCP lease now said "use 192.168.0.110 for DNS" (the modem hands that to everyone), so gelkube was using its own AdGuard Home. Fixed with `use-dns: false` and explicit nameservers, for both the cable and (with `netplan set`, without applying) the Wi-Fi:
```yaml
      nameservers:
        addresses: [192.168.0.1, 1.1.1.1]
```

**The real fix:** this modem won't reserve an address that's *in use*, even by the device asking (the same thing happened with `.102` in [04](04-network-housekeeping.md)). The standard way for servers is a **fixed address outside the modem's DHCP pool**. Modem → Advanced Setup → LAN Settings → **DHCP Settings → Beginning DHCP Address: `192.168.0.120`** (was `.102`). Now the modem only hands out `.120`–`.254`, and `.110` can never be given to another device. No reservation needed.

## Step 4: Fully static cable, pinned k3s, updates, reboot

**Commands:**
```bash
sudo tee /etc/netplan/60-ethernet.yaml > /dev/null <<'EOF2'
network:
  version: 2
  ethernets:
    enx00e04c502f70:
      dhcp4: false
      addresses: [192.168.0.110/24]
      routes:
        - to: default
          via: 192.168.0.1
          metric: 100
      nameservers:
        addresses: [192.168.0.1, 1.1.1.1]
      optional: true
EOF2
sudo netplan try
echo 'node-ip: 192.168.0.110' | sudo tee -a /etc/rancher/k3s/config.yaml
sudo apt update && sudo apt full-upgrade -y && sudo reboot
```

**What it does:**
- the cable has **only** `.110`, its own default route through the modem, and DNS that doesn't depend on AdGuard Home
- `netplan try` also brought Wi-Fi back up as the backup
- `node-ip` pins k3s to `.110`, so it can never pick Wi-Fi's address after a reboot
- installs waiting updates, then reboots

**What broke:** the SSH session dropped halfway through the upgrade (`client_loop: send disconnect: Connection reset`) while **libvirt** was being upgraded (it restarts its virtual network). `pgrep -a "apt|dpkg"` showed the upgrade had died with the session. Recovered with:
```bash
tmux
sudo dpkg --configure -a
sudo apt full-upgrade -y
```
`tmux` keeps a session running even if SSH drops (`tmux attach` to get back). `dpkg --configure -a` finishes packages that were cut off. "Not upgrading yet due to phasing" for 5 mesa packages is normal: Ubuntu rolls some updates out gradually.

## Result

**Commands** (after the reboot):
```bash
ip -br addr show enx00e04c502f70; ip -br addr show wlp0s20f3
grep nameserver /etc/resolv.conf
kubectl get nodes -o wide
kubectl -n adguard-home get svc
```

**What happened:**
```
enx00e04c502f70  UP   192.168.0.110/24
wlp0s20f3        UP   192.168.0.122/24 metric 600
nameserver 192.168.0.1
nameserver 1.1.1.1
NAME      STATUS   ROLES           INTERNAL-IP     KERNEL-VERSION
gelkube   Ready    control-plane   192.168.0.110   7.0.0-44-generic
adguard-home   LoadBalancer   10.43.62.161   192.168.0.110,100.99.121.82   53/UDP,53/TCP,3000/TCP
```
- Cable: `.110` only. Wi-Fi: backup on `.122` (from the new pool).
- gelkube's own DNS: the modem, then Cloudflare. Never itself.
- k3s: Ready on `.110`, new kernel `7.0.0-44`.
- AdGuard Home: still on `192.168.0.110` and the Tailscale address.

## What broke and how I fixed it

| Problem | Cause | Fix |
|---|---|---|
| Modem: "This IP address is already used" for the cable's reservation | The modem won't reserve an address that's in use, even by the device asking | Move the DHCP pool to start at `.120`; keep `.110` as a static address outside it |
| House had no DNS for a few minutes | `.110` was freed from Wi-Fi before the cable had it | Gave the cable `.110` as a static address right away |
| gelkube used its own AdGuard Home for DNS again | The modem's DHCP hands out `192.168.0.110` as DNS to every device, gelkube included | `use-dns: false` + `nameservers: [192.168.0.1, 1.1.1.1]` on both links |
| `resolvectl revert` didn't clear Wi-Fi's DNS | networkd re-pushed it; it was only harmless because it was last in the list | Wi-Fi netplan `use-dns: false`, applied with the final config |
| SSH dropped during `apt full-upgrade` and killed it | Upgrading libvirt restarts its virtual network | `tmux`, `dpkg --configure -a`, run the upgrade again |
| `grep: /etc/netplan/60-ethernet.yaml: Permission denied` | netplan files are `chmod 600` (root only) | `sudo grep` |
| `ssh ethansroka@gelkube` from the desktop failed | The desktop isn't on Tailscale and AdGuard Home doesn't resolve local names | Use `192.168.0.110` (or add `[//]192.168.0.1` as an upstream in AdGuard Home) |
