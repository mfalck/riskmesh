# Installing the desktop application on Windows

[`tools/install-windows.ps1`](../tools/install-windows.ps1) installs RiskMesh for
one user, without administrator rights and without git. It needs Python 3.10 or
later from [python.org](https://www.python.org/downloads/windows/), which
includes the `py` launcher.

1. Download `install-windows.ps1` from the `tools` folder on GitHub (*Download
   raw file*).
2. Open PowerShell in the folder where you saved it and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
   ```

   `-ExecutionPolicy Bypass` applies to this one run only. It does not change
   your computer's settings.

3. Start RiskMesh with the shortcut on the desktop or in the Start menu.

It takes a few minutes, most of them spent downloading the desktop toolkit
(PySide6).

## What it does

| Folder | What is there |
| --- | --- |
| `%USERPROFILE%\RiskMesh\venv` | the program: Python's virtual environment with RiskMesh |
| `%USERPROFILE%\RiskMesh\data` | your data and `riskmesh.toml`, the configuration. Back this folder up |

The shortcut starts the desktop application in the data folder, so it uses the
configuration and data there. The script never overwrites a configuration that
is there already, and never touches your data.

## Updating

Run the script again with the same folder. RiskMesh is installed again from
GitHub, so fixes arrive even when the version number is the same; your data and
configuration stay.

## Options

| Option | What it does |
| --- | --- |
| `-Folder C:\RiskMesh-pilot` | install somewhere else (the folders above are then under it) |
| `-Python 3.14` | use that Python. Default: the newest 3.10 or later that `py -0` lists |
| `-Source v1.0.0` | install a released version. Also a branch, a `.zip` URL or a local folder with the source |
| `-Demo` | load the example company into a new, empty data folder, to try RiskMesh out |
| `-NoShortcut` | no shortcuts |

If the desktop toolkit is not yet available for the newest Python, the script
says so; run it again with an older one, such as `-Python 3.14`. A virtual
environment keeps the Python it was made with. To change it, delete the `venv`
folder and run the script again; the data folder stays.

## Removing it

Delete the `venv` folder and the two shortcuts named RiskMesh. Delete the
`data` folder only when you no longer need the data in it.
