{
  inputs = {
    # Выберите нужную ветку nixpkgs (unstable или 24.05)
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";

    # Укажите актуальный репозиторий для float
    float.url = "github:DV0RFValera/NixOS-1";
  };

  outputs = { self, nixpkgs, float, ... }@inputs: {
    nixosConfigurations.your-hostname = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [
        ./configuration.nix
        {
          config._module.args.inputs = inputs;
        }
      ];
    };
  };
}
