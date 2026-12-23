{ lib
, stdenv
, python3
, gtk4
, gobject-introspection
, wrapGAppsHook4
, bluez
, brightnessctl
, networkmanager
, wireplumber
, util-linux
, grim
, slurp
, gtk4-layer-shell
, wlsunset
, swaynotificationcenter
, swaylock-effects
, niri
, systemd
}:

let
  python = python3.withPackages (ps: [ ps.pygobject3 ]);
in
stdenv.mkDerivation {
  pname = "bt-gui";
  version = "0.4.1";
  src = ./.;

  nativeBuildInputs = [ wrapGAppsHook4 gobject-introspection ];
  buildInputs = [ gtk4 gtk4-layer-shell ];

  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p $out/bin $out/share/applications
    cp main.py $out/bin/bt-gui
    chmod +x $out/bin/bt-gui
    substituteInPlace $out/bin/bt-gui \
      --replace-fail '#!/usr/bin/env python3' '#!${python}/bin/python3'
    cat > $out/share/applications/bt-gui.desktop <<EOF
    [Desktop Entry]
    Type=Application
    Name=Fast Settings
    Comment=Bluetooth, WiFi и быстрые настройки
    Exec=bt-gui
    Icon=bluetooth
    Categories=Settings;
    EOF
    runHook postInstall
  '';

  # все внешние команды должны быть в PATH программы
  preFixup = ''
    gappsWrapperArgs+=(
      --prefix PATH : ${lib.makeBinPath [ bluez brightnessctl networkmanager wireplumber util-linux grim slurp wlsunset swaynotificationcenter swaylock-effects niri systemd ]}
      --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ gtk4-layer-shell ]}
    )
  '';

  meta = with lib; {
    description = "Fast Settings Overlay: Bluetooth, WiFi и быстрые настройки";
    license = licenses.mit;
    platforms = platforms.linux;
    mainProgram = "bt-gui";
  };
}
