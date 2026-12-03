"""Build the local VSIX using the container's Python standard library."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile

vscode = Path(__file__).resolve().parents[2] / ".vscode"
source = vscode / "work-jatt-extension"
package = json.loads((source / "package.json").read_text())
cache = Path.home() / ".cache/work-jatt"
cache.mkdir(parents=True, exist_ok=True)

manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id={quoteattr(package["name"])} Version={quoteattr(package["version"])}
      Publisher={quoteattr(package["publisher"])} />
    <DisplayName>{escape(package["displayName"])}</DisplayName>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value={quoteattr(package["engines"]["vscode"])} />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace" />
      <Property Id="Microsoft.VisualStudio.Code.ExecutesCode" Value="true" />
    </Properties>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code" /></Installation>
  <Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" /></Assets>
</PackageManifest>
"""
content_types = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".js" ContentType="application/javascript" />
  <Default Extension=".json" ContentType="application/json" />
  <Default Extension=".py" ContentType="application/octet-stream" />
  <Default Extension=".sh" ContentType="application/x-sh" />
  <Default Extension=".vsixmanifest" ContentType="text/xml" />
</Types>
"""
files = (
    source / "package.json",
    source / "extension.js",
    vscode / "setup-t3-workspace.sh",
    vscode / "setup-t3-workspace.py",
)
with NamedTemporaryFile(dir=cache, delete=False) as staged:
    temporary = Path(staged.name)
    try:
        with ZipFile(staged, "w") as archive:
            archive.writestr("extension.vsixmanifest", manifest)
            archive.writestr("[Content_Types].xml", content_types)
            for file in files:
                archive.write(file, f"extension/{file.name}")
        staged.close()
        temporary.replace(cache / "work-jatt.vsix")
    finally:
        temporary.unlink(missing_ok=True)
