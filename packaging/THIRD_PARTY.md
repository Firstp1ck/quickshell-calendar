# Third-party notices

Quickshell Calendar's own code is MIT licensed. The icon was drawn for this project
and has the same license.

## In the source code

`quickshell/calendar/windows_zones.py` lists the time zone names of Windows with
their IANA names. The list comes from the Unicode CLDR data, copyright Unicode, Inc.,
under the [Unicode License V3](../LICENSES/Unicode-3.0.txt).

The interface uses the font JetBrainsMono Nerd Font for its text and its symbols.
The symbols come from Font Awesome, which is part of that font. The font has the SIL
Open Font License 1.1. The source code only names it.

## In the AppImage

The AppImage also contains independently licensed software: Quickshell (LGPL-3.0), Qt
and its plugins (see the license files in the matching Qt source release), Python with
OpenSSL and SQLite, system libraries from Ubuntu, the Python package tzdata
(Apache-2.0) with the public domain IANA time zone data, and JetBrainsMono Nerd Font
in Regular and Bold. These components retain their own licenses.

The build saves Ubuntu package versions and copyright notices in
`usr/share/licenses/quickshell-calendar` inside the AppImage. The accompanying
`Quickshell_Calendar-corresponding-sources.tar` contains the matching Ubuntu source
packages, Qt source release, Quickshell checkout and packaging recipe. Distribute
this source artifact alongside the AppImage. Review the generated inventory and
notices before a public release, including any new runtime dependency.

The AppImage can be extracted with `--appimage-extract`. Its Qt libraries remain
shared libraries and may be replaced in the extracted AppDir. Use the same Qt
version when rebuilding Quickshell because it uses Qt private interfaces.

Build tools and their source checkouts are recorded separately in the source
artifact.
