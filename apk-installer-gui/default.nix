{ lib
, stdenv
, python3
, gtk4
, gobject-introspection
, wrapGAppsHook4
, android-tools
, kdePackages
}:

stdenv.mkDerivation {
  pname = "apk-installer-gui";
  version = "0.2.0";

  src = ./.;

  nativeBuildInputs = [
    wrapGAppsHook4
    gobject-introspection
  ];

  buildInputs = [
    gtk4
    (python3.withPackages (ps: [ ps.pygobject3 ]))
  ];

  dontBuild = true;

  installPhase = ''
    runHook preInstall

    mkdir -p $out/bin $out/share/applications
    cp main.py $out/bin/apk-installer-gui
    chmod +x $out/bin/apk-installer-gui

    cat > $out/share/applications/apk-installer-gui.desktop <<EOF
    [Desktop Entry]
    Type=Application
    Name=APK + OBB установщик
    Comment=Установка APK и OBB на телефон или Quest через ADB
    Exec=apk-installer-gui
    Categories=Utility;
    Terminal=false
    EOF

    runHook postInstall
  '';

  # adb должен быть в PATH программы
  preFixup = ''
    gappsWrapperArgs+=(
      --prefix PATH : ${lib.makeBinPath [ android-tools kdePackages.kdialog ]}
    )
  '';

  meta = with lib; {
    description = "GUI установщик APK и OBB через ADB";
    platforms = platforms.linux;
  };
}
