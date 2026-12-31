{ config, pkgs, ... }:

{
  imports = [ ./hardware-configuration.nix ];

  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;

  networking.hostName = "nixos-optimal";
  networking.networkmanager.enable = true;
  # Wi-Fi power saving causes ping spikes in games
  networking.networkmanager.wifi.powersave = false;

  time.timeZone = "America/St_Johns";
  i18n.defaultLocale = "en_CA.UTF-8";
  console.keyMap = "us";

  services.xserver.xkb = {
  layout = "us,ru";
    # Note that the trailing comma is required: https://github.com/NixOS/nixpkgs/issues/359830
    variant = "workman,";
    options = "grp:win_space_toggle";
  };

  users.users.optimal = {
    isNormalUser = true;
    description = "Daniel";
    extraGroups = [ "wheel" "networkmanager" "video" "audio" "ydotool" ];
    initialPassword = "nixos";
  };

  programs.niri.enable = true;
  programs.zsh.enable = true;
  programs.steam.enable = true;

  services.greetd = {
    enable = true;
    settings.default_session = {
      command = "${pkgs.tuigreet}/bin/tuigreet --time --cmd niri-session";
      user = "greeter";
    };
  };

  security.rtkit.enable = true;
  services.pipewire = {
    enable = true;
    alsa.enable = true;
    alsa.support32Bit = true;
    pulse.enable = true;
  };

  hardware.bluetooth.enable = true;
  hardware.bluetooth.powerOnBoot = true;

  hardware.graphics = {
    enable = true;
    enable32Bit = true;
    extraPackages = [ pkgs.intel-media-driver ];
  };

  services.xserver.videoDrivers = [ "modesetting" "nvidia" ];
  hardware.nvidia = {
    modesetting.enable = true;
    powerManagement.enable = false;
    open = false;
    package = config.boot.kernelPackages.nvidiaPackages.legacy_580;
    prime = {
      offload.enable = true;
      offload.enableOffloadCmd = true;
      intelBusId = "PCI:0:2:0";
      nvidiaBusId = "PCI:1:0:0";
    };
  };

  environment.systemPackages = with pkgs; [
    kitty
    xwayland-satellite
    fuzzel
    firefox
    git
    rsync
    python3
    nano
    brightnessctl
    bluez
    wl-clipboard
    grim
    slurp
    geany
    waybar
    swaybg
    mako
    swaylock-effects
    awww
    mpvpaper
    swaynotificationcenter
    walker
    elephant
    swayosd
    wlogout
    terminaltexteffects
    libnotify
    fastfetch
    lutris
    zip
    pkgs.sidequest
    unzip
    telegram-desktop
    yazi
    android-tools
    (callPackage ./bt-gui { })
    (callPackage ./apk-installer-gui { })
  ];
   
   nixpkgs.config.permittedInsecurePackages = [
  "sidequest-1.4.2"
  ];
  
  
	services.logind.settings.Login = {
  HandleLidSwitch = "ignore";
  HandleLidSwitchExternalPower = "ignore";
};

	programs.ydotool.enable = true;
	networking.firewall.allowedTCPPorts = [ 8765 ];


  environment.shellAliases = {
    sns = "sudo nixos-rebuild switch --flake /etc/nixos#nixos-optimal";
    "nix.cfg" = "sudo nano /etc/nixos/configuration.nix";
    fx = "tte decrypt --typing-speed 3";
    fxrain = "tte rain";
    fxmatrix = "tte matrix";
  };

  systemd.user.services.push-configs = {
    # systemd user services get an almost empty PATH on NixOS:
    # without this the scripts die on "env: bash: No such file or directory"
    path = with pkgs; [ bash git rsync openssh libnotify procps gnugrep gnused coreutils util-linux mako waybar swaybg fuzzel "/run/current-system/sw/bin" ];
    description = "Sync configs to GitHub";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "%h/NixOs-1/scripts/push-configs.sh";
    };
  };
  systemd.user.services.auto-update-configs = {
    # systemd user services get an almost empty PATH on NixOS:
    # without this the scripts die on "env: bash: No such file or directory"
    path = with pkgs; [ bash git rsync openssh libnotify procps gnugrep gnused coreutils util-linux mako waybar swaybg fuzzel "/run/current-system/sw/bin" ];
    description = "Pull and apply config updates from GitHub";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "%h/NixOs-1/scripts/auto-update-configs.sh";
    };
  };
  systemd.user.timers.auto-update-configs = {
    description = "Check GitHub for config updates every minute";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "1min";
      OnUnitActiveSec = "1min";
      Persistent = true;
    };
  };
  systemd.user.timers.push-configs = {
    description = "Sync configs to GitHub every hour";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "10min";
      OnUnitActiveSec = "1h";
      Persistent = true;
    };
  };

  fonts.packages = with pkgs; [ nerd-fonts.jetbrains-mono ];

  nix.settings.experimental-features = [ "nix-command" "flakes" ];
  nixpkgs.config.allowUnfree = true;

  system.stateVersion = "25.11";
}
