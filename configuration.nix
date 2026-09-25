{ config, lib, pkgs, ... }:
	{
	imports = [
		./hardware-configuration.nix
	];
	boot.loader.systemd-boot.enable = true;
	boot.loader.efi.canTouchEfiVariables = true;

	networking.hostName = "nixos-optimal";

	networking.networkmanager.enable = true;

	time.timeZone = "Canada/St.Johns";
	i18n.defaultLocale = "en_CA.UTF-8";

	console = {
		font = "Lat2-Terminus16";
		keyMap = "en";
};
	hardware.graphics = {
		enable = true;
		enable32Bit = true; 
};
	environment.sessionVariables = {
		NIXOS_OZONE_WL = "1";
		#XDG_CURRENT_DESKTOP = "sway";
};
	
	
	programs.sway = {
		enable = true;
		wrapperFeatures.gtk = true;
		extraPackages = with pkgs; [
			swaylock
			swayidle
			swaybg		   #Wallpaper
			waybar
			rofi
			grim		   #Screenshot
			slurp		   #AreaScreenshot
			wl-clipboard	   #Clipboard
			alacritty          #Console
	];
};

	xdg.portal = {
		enable = true;
		wlr.enable = true;
		extraPortals = [ pkgs.xdg-desktop-portal-gtk ];
};

	services.xserver.enable = true;
	services.displayManager.gdm.enable = true;
	


	security.rtkit.enable = true;
	services.pipewire = {
		enable = true;
		alsa.enable = true;
		alsa.support32Bit = true;
		pulse.enable = true;
};

	users.users.optimal = {
		isNormalUser = true;
		extraGroups = [ "wheel" "networkmanager" "video" "audio" ];
		packages = with pkgs; [
			firefox
			git
			nano
	];
};
	nixpkgs.config.allowUnfree = true;

	system.stateVersion = "24.05";

}
