# GPA 6.1.2 source analysis (validation, project model, upload)

Source: `GiraProjectAssistant_6.1.2.1729_WPFSetup.zip`, decompiled with ILSpy 8.2 (local, not committed).
Working copy: `.tmp/gpa-install/src/<Assembly>/` (C#), `.tmp/gpa-install/asm/` (DLLs).
Tools: `.tools/cabextract`, `.tools/dotnet` (8.0), `.tools/ilspy/ilspycmd`.

## How the install was unpacked
Setup.exe (WiX Burn) -> attached CAB -> `a4` (MSI) -> embedded CAB stream -> 7,605 files with MSI keys as names.
Managed assemblies were renamed by their assembly name with `dnfile`. `bsdtar` cannot do LZX here; use `cabextract`.

## .gpa file format
- ZIP (not encrypted). Entities are XML (`conf:` namespace `http://service.schema.gira.de/configuration`), links are `.assoc`.
- Passwords inside the XML are encrypted per entry with the project password (`ProjectEncryption`, `EntryElementEncryption`).
  The file here is exported "ohne Passwörter", so it is not needed to read it.
- `commissioningsnapshots/.../projectzips/*.bin` is a full copy of the last downloaded project (ZIP in ZIP).
  This is the state the X1 has, and the base for the 3-way merge.
- Logic data: `applications/<app>/logic/<id>/logicpages/<page>/{logicnodes,logicconnections}/*.xml` (editor model),
  and generated artefacts `roots/*.bin` (table of contents JSON), `files/*.bin` (graph JSON),
  `filecontainers/*/logicnodecollection/*.bin` (signed ZIP of node DLLs + `Manifest.json`).

## Logic validation (`LogicEditorValidator`, `Kingfisher.LogicModule.Editor`)
Runs per page, in this order. All errors block "Download".
1. `GraphController.CreatePageGraphs` -> `PageElements.SplitGraphs`. A cycle throws `InvalidOperationException` ("graph cycle").
   A node whose description cannot be built returns null ("update logic nodes").
2. Per node, ports (`ValidatePortsInternal`):
   - Required input not connected -> Error. Visible, unrequired input not connected -> Warning.
   - Input is a parameter (`IsInput=false`) with null value and required -> Error.
   - `DatapointEvent` and `DatapointAction` count as required on every port (legacy rule).
   - Converter chain from every visible output must resolve.
3. Per node, `NodeRuntime.Validate(language)` -> the node DLL's own `ILogicNode.Validate` (`ValidationResult{HasError,Message}`).
4. Per connection (`ValidateConnections`): both nodes exist, both ports exist and `IsVisible`,
   type check `CheckConnectionTypes` (`MinimalPortType.IsAssignableTo`), min/max range overlap -> Warning.
5. G1 first-gen (`GILOMOKX01`, "Entwürfe" tile) rejects node packages with `PackageFormatVersion` > 1.0.0.
6. `DeviceConstraintsValidator`: RAM and flash estimate vs. `AvailableRAM`/`AvailableFlash` of the tile (X1: 32768 / 4096). Warning only.

Port types: Binary, Byte, UShort, UInt, ULong, Int, Long, Double, String, DateTime, TimeSpan, Enum, Struct, DataPoint, Any (`LogicModule.ObjectModel.TypeSystem`).
Node catalogue shipped in the install (`file_NODES_*`): Timing, Basic control, Logic gates, Comparison, Arithmetic, Conversion, Controller, Input/Output, G1 nodes.
Every node's ports, types and defaults are in the node DLL, so the checker must load them (see plan).

## Project-wide validation (before download)
`ValidationServiceLogic` runs all `IValidator`s. Relevant ones:
- `KnxDataPointValidator`: datapoint without any GA -> Warning; write GA without write flag, etc. (feature toggle).
- `Knx2GdsTypeMappingValidator`: KNX DPT must map to a GDS value type.
- `DeviceDataPointValidator`, `DataPointPropertiesValidator`, `ChannelRefValidator`, `GpaConfigurationValidator`, `DeviceVersionValidator`, `DeviceSpecificValidator`, `GiraDeviceValidator`.
- `ProjectIntegrityService` rules (repair or validate): `ChannelRefModelRule`, `ChannelviewModelRule`, `DataPointInfoRule`,
  `GroupAddressInformationModelRule`, `FunctionTimerReferenceRule`, `SceneSetModelRule`, `SwitchTimeSetModelRule`, `UserProfileRule`,
  `LogicalNameRule`, `ProjectSettingsRule`, `SnapshotRule`, `CommissioningStateRule`, `ProjectFirmwareIntegrityRule`.
- XSD validation (`XmlSchemaValidatorNet4`) is used for device packages, not for project entities.

## UI construction
- The function and channel catalogue is not in GPA but in the device firmware package: `GPA/definitions.xml`, `functions.xml`,
  `knx-definitions.xml`, `knx-functions.xml`, ... (inside `projects/*/firmwares/*.bin`, also in the install's firmware CABs).
  Each function lists `FunctionParameters` (id, label, type, min/max, default, dependencies) and datapoint slots.
  The `channelviews/*.xml` entries in the .gpa are instances of these functions.
- Shell is WPF + Prism-style modules (`Kingfisher.Core.Ui`, `Kingfisher.Modules.*`). The logic editor is a diagram (`LogicDiagramViewModel`).
- Datapoint binding: a function's datapoint view links (`datapointviews/*/knxdatapoints/*.assoc`) to a `KnxDataPoint` entity
  (read/write/listener GA, DPT, flags). Logic `DatapointAction/Event` nodes reference a datapoint entity id in the `datapoint` parameter.

## Download to the X1 ("commissioning")
`DownloadCommissioningOperation` builds these steps:
validate -> read device state -> fetch device project (`GET {config}/operations/export`) -> 3-way hash merge with the stored snapshot ->
validate -> `LogicModuleCommissioningPlugin.GenerateData` (graphs -> `files/*.bin`, node ZIPs, `roots/*.bin` TOC; `SplitGraphs` hashes the graph JSON with SHA-1) ->
`CommissioningDataCreator` (export ZIP) -> `ProjectStreamingService.FilterProjectEntries` -> decrypt entries ->
`POST {ConfigurationServiceUrl}/operations/import[?appDataReset=true][&autoBackupAfterCommissioning=true]`, `application/octet-stream`, body = project ZIP ->
persist merge result, device settings (`/devicesettings`), optional second merge.
`ConfigurationServiceUrl` = `<ServiceUrl from UPnP/device description>/configuration`. Auth: HTTPS with device credentials (`CreateSecureDeviceConnection`).
HTTP 2xx = ok, 202 = warning, else error body is shown.

## Plan: reader and checker
1. **Reader** (`pygira/gpa/`): open .gpa and nested snapshot ZIP, parse entities and assocs into dataclasses (project, channelviews,
   datapointviews, knxdatapoints, group address infos, logic pages/nodes/connections, TOC/graph JSON). Round-trip test: read -> write -> byte-compare XML.
2. **Node catalogue**: parse `Manifest.json` of each node ZIP. Port names, types and required flags are in the DLLs, so extract them once with a
   small ILSpy/`dnfile` script into `nodes.json` (checked in, with source version).
3. **Checker**: port the rules above as Python rules (graph cycle, required ports, port exists, type assignable, datapoint set,
   GA exists in `knxgroupaddressinformations`, DPT mapping, function links, stale GA references, logical-name uniqueness).
   Each rule cites the GPA class it copies. Output: errors vs. warnings like GPA.
4. **Ground truth for the checker**: run real GPA validation. Options: (a) Windows machine with GPA 6.1.2 (manual, baseline);
   (b) headless harness: load `Kingfisher.LogicModule.Editor` + `Kingfisher.Core.Project` under .NET 8 on macOS.
   Both assemblies are .NET Framework WPF, so (b) is unlikely to load. Start with (a), and compare checker output with GPA's message list on good and mutated files.
5. **Generator**: build entities from the xknx project (GA list, functions, rooms) using GPA-created files as templates for each entity type.
   Only add entities, never invent ids for existing ones. Logic: write page, nodes and connections as XML + regenerate graph JSON/TOC the way `GenerateData` does.
6. **Upload to X1**: two safe stages. First `GET /operations/export` (read-only) to see the real ZIP the X1 returns.
   Then `POST /operations/import` of a ZIP built by GPA semantics, only after the user says yes for that device.
   The merge/snapshot logic (hash comparison) is needed to avoid wiping user data on the device; do not skip it.

## Open questions
- Exact `ServiceUrl` (port, path) from the X1 UPnP description. Read it from the device, do not guess.
- Does the X1 accept a ZIP without the encrypted passwords step? Check `DecryptionStepFactory` and `ProjectFilter.TryFilterVisuMaster`.
- Node DLL `Validate` implementations (e.g. `DatapointAction`) are not read yet.
- The earlier firmware transfer failure on W1 (see `docs/gpa-firmware-update-research.md`) shows device writes can brick. No writes before the read-only export works.
