# PKG-03: the flake checks. A function of { pkgs, lib, self, inputs }; flake.nix
# imports it only on Linux, so the darwin systems evaluate to no checks.
{ pkgs, lib, self, inputs }:

import ./vm-test.nix { inherit pkgs lib self; }
