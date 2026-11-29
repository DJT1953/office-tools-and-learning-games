# Regain File-Folder Ownership.ps1
# The window for Regain File-Folder Ownership. It gives a person back their own files:
# they become the owner, they can open and change everything, and Read-only is turned off.
# It works on Desktop, Downloads, Documents, Pictures, Music, Videos and any other folder
# picked, all the way down, but leaves alone folders with "Claude" in the name, Git
# projects, links to other places and folders on a leave-alone list. "Check" only counts;
# "Fix them" saves an undo list first, so "Undo the last fix" can put everything back.
#
# Start it by double-clicking "Regain File-Folder Ownership.cmd". It runs twice: first as
# the person who double-clicked (to note who they are and where their folders are), then
# again with admin rights (Windows asks). Only an administrator of the PC can use it, and
# only in their own account: admin rights given by another account's password are refused,
# so nobody can use it to take files with someone else's permission.
param([string]$Info)

# Windows PowerShell (part of every Windows 10 and 11) runs this. Someone who starts it from
# PowerShell 7 instead gets it handed over, so the window behaves the same for everyone.
# (Before anything else: PowerShell 7's module folders must not be passed on to it.)
if ($PSVersionTable.PSEdition -eq 'Core') {
    Remove-Item Env:PSModulePath -ErrorAction SilentlyContinue
    $winPs = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    Start-Process -FilePath $winPs -ArgumentList ('-NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $PSCommandPath)
    return
}

# Only Windows' own PowerShell modules, never ones from the person's Documents folder: this
# runs with admin rights, and a module planted there could otherwise be loaded instead.
$env:PSModulePath = Join-Path $PSHOME 'Modules'

$ErrorActionPreference = 'Stop'
$AppName = 'Regain File-Folder Ownership'
$AppVersion = '1.0.0'
$ScriptPath = $MyInvocation.MyCommand.Path
$AppDir = [IO.Path]::GetDirectoryName($ScriptPath)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

function Show-Message([string]$Text, [string]$Buttons = 'OK', [string]$Icon = 'Information') {
    return [System.Windows.Forms.MessageBox]::Show($Text, $AppName, $Buttons, $Icon)
}

# This runs in a hidden PowerShell window, so an unexpected error while starting would close
# it without a word. Say what happened instead. (A trap covers the whole script from its first
# line, which is why Show-Message comes before it. Errors inside the window's buttons don't
# come here: Windows shows those itself, and the window stays open.)
trap {
    try {
        Show-Message ("$AppName ran into a problem while starting and has to close. None of your files were changed.`n`n" +
            $_.Exception.Message) 'OK' 'Error' | Out-Null
    } catch {}
    exit 1
}

# High-contrast themes (for people who see poorly) pick their own colors: forcing black text
# there would put black on black, so the window only sets colors when no such theme is on
$HighContrast = [System.Windows.Forms.SystemInformation]::HighContrast

function Test-HasAdminRights {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Is this account one of the PC's administrators? Before Windows' "Yes" an administrator's
# Administrators group is switched off ("used for deny only"), but it is still listed.
# A standard account doesn't have it at all. The group's number (S-1-5-32-544) is the
# same in every language of Windows.
function Test-IsAdministratorAccount {
    if (Test-HasAdminRights) { return $true }
    try {
        $groups = & (Join-Path $env:WINDIR 'System32\whoami.exe') /groups /fo csv /nh 2>$null
        return [bool]($groups | Where-Object { $_ -match '"S-1-5-32-544"' })
    } catch { return $false }
}

# Windows 11's "Administrator protection" (a switch in Windows Security), when it is on, gives
# admin rights to a separate hidden account, never to the person. This program would then make
# that hidden account the owner instead of them, so it explains and stops. (Microsoft's policy
# "Configure type of Admin Approval Mode": 1 = the usual way, 2 = with Administrator protection.)
function Test-AdministratorProtection([string]$Key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System') {
    try { return ([int]((Get-ItemProperty -LiteralPath $Key -Name TypeOfAdminApprovalMode -ErrorAction Stop).TypeOfAdminApprovalMode) -eq 2) }
    catch { return $false }
}
$AdminProtectionText = "Windows' Administrator protection is turned on for this PC. With it, Windows gives admin rights " +
    "to a separate hidden account instead of to you, so $AppName can't make you the owner of your files.`n`n" +
    "To use $AppName, turn Administrator protection off for a while: open Windows Security, click " +
    "Account protection, turn off Administrator protection, and restart the PC. Turn it back on afterward " +
    "(that needs another restart)."

# ---------------------------------------------------------------- step 1: get admin rights
# The first run, as the person who double-clicked, only checks they are an administrator and
# asks Windows for admin rights, passing along who they are.

if (-not $Info) {
    if (Test-AdministratorProtection) {
        Show-Message $AdminProtectionText 'OK' 'Warning' | Out-Null
        return
    }
    if (-not (Test-IsAdministratorAccount)) {
        Show-Message ("$AppName can only be used by an administrator of this PC, in their own account.`n`n" +
            "$([Security.Principal.WindowsIdentity]::GetCurrent().Name) is a standard account. " +
            "Ask the PC's owner to sign in to their own account and run it there.") 'OK' 'Warning' | Out-Null
        return
    }
    $Info = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if (-not (Test-HasAdminRights)) {
        # The admin-rights copy can't see drive letters joined to network folders (Windows keeps
        # those separate), so started from one it would fail with no word at all
        $drive = [IO.Path]::GetPathRoot($ScriptPath)
        if ($drive -match '^[A-Za-z]:\\$' -and ([IO.DriveInfo]$drive).DriveType -eq 'Network') {
            Show-Message ("$AppName can't be started from a network drive ($drive).`n`n" +
                "Copy its folder to this PC first, for example to Documents, and start it from there.") 'OK' 'Warning' | Out-Null
            return
        }
        $ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $argLine = '-NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -Info {1}' -f $ScriptPath, $Info
        try { Start-Process -FilePath $ps -ArgumentList $argLine -Verb RunAs | Out-Null }
        catch {
            Show-Message ("$AppName needs admin rights to change who owns files, and Windows didn't give them.`n`n" +
                "Double-click it again and click Yes when Windows asks.") 'OK' 'Warning' | Out-Null
        }
        return
    }
}

# ---------------------------------------------------------------- step 2: with admin rights
# Nothing is taken from the first run except who started it, and that must be who said Yes.
# Everything else is worked out here again, from Windows itself.

$runningAs = [Security.Principal.WindowsIdentity]::GetCurrent()
if ($runningAs.User.Value -ne $Info -or -not (Test-HasAdminRights)) {
    # (Administrator protection switched on after the first run started gives the same mismatch)
    if (Test-AdministratorProtection) { Show-Message $AdminProtectionText 'OK' 'Warning' | Out-Null; return }
    Show-Message ("$AppName can only be used by an administrator of this PC, in their own account.`n`n" +
        "Windows gave admin rights to $($runningAs.Name), but someone else started it. " +
        "For safety it only works when the same administrator does both.") 'OK' 'Warning' | Out-Null
    return
}
$MySid = $runningAs.User.Value
$MyName = $runningAs.Name

# One window at a time, so two fixes can't run over the same files and mix up their undo lists
# (for every account on the PC: two people fixing a shared folder at once could mix up its undo lists)
$isFirst = $false
try { $script:OneAtATime = New-Object System.Threading.Mutex($true, 'Global\RegainFileFolderOwnership', [ref]$isFirst) }
catch { $isFirst = $false }   # held by something that won't let it be shared: treat it as open
if (-not $isFirst) {
    Show-Message ("$AppName is already open. Use the window that is open (it may be behind other windows).`n`n" +
        "If someone else is signed in to this PC with it open, it has to be closed there first.") | Out-Null
    return
}

# Where every account's user folder is, from the PC's own settings (only admins can change those)
$profileList = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
$ProfilesFolder = [Environment]::ExpandEnvironmentVariables((Get-ItemProperty -LiteralPath $profileList).ProfilesDirectory).TrimEnd('\')
$MyProfile = [Environment]::ExpandEnvironmentVariables((Get-ItemProperty -LiteralPath (Join-Path $profileList $MySid)).ProfileImagePath).TrimEnd('\')

# This account's own folders
$downloads = $null
try { $downloads = (New-Object -ComObject Shell.Application).NameSpace('shell:Downloads').Self.Path } catch {}
if (-not $downloads) { $downloads = Join-Path $MyProfile 'Downloads' }
$Places = [ordered]@{
    Desktop   = [Environment]::GetFolderPath('Desktop')
    Downloads = $downloads
    Documents = [Environment]::GetFolderPath('MyDocuments')
    Pictures  = [Environment]::GetFolderPath('MyPictures')
    Music     = [Environment]::GetFolderPath('MyMusic')
    Videos    = [Environment]::GetFolderPath('MyVideos')
}

# Settings, undo lists and the full list live in C:\ProgramData\Regain File-Folder Ownership, in
# folders only administrators can change. (In the person's own AppData, a harmful program
# running as them could rewrite an undo list, and "Undo" runs with admin rights.) Folders are
# made with these permissions from the start: Windows (SYSTEM) and administrators may do
# everything; an owner who isn't an administrator ("OWNER RIGHTS") may only read.
$SafeSddl = 'O:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FR;;;OW)'

function Assert-AdminsOnly([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force
    $acl = Get-Acl -LiteralPath $Path
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $ok = -not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -and ($owner -in 'S-1-5-32-544', 'S-1-5-18')
    foreach ($r in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($r.AccessControlType -ne 'Allow') { continue }
        $sid = $r.IdentityReference.Value
        if ($sid -in 'S-1-5-32-544', 'S-1-5-18') { continue }
        # Any write, delete or permission-changing right for anyone else makes it unsafe
        if ($sid -eq 'S-1-3-4' -and ([int64]$r.FileSystemRights -band 0x500D0156) -eq 0) { continue }
        $ok = $false
    }
    if (-not $ok) {
        throw ("The folder $Path isn't safe to use: someone other than an administrator made it or can change it.`n`n" +
            "Delete that folder, then start $AppName again. (C:\ProgramData is hidden: to find it, type " +
            "C:\ProgramData into File Explorer's address bar and press Enter.)")
    }
}

function New-SafeFolder([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        $ds = New-Object System.Security.AccessControl.DirectorySecurity
        $ds.SetSecurityDescriptorSddlForm($SafeSddl)
        [void][IO.Directory]::CreateDirectory($Path, $ds)
    }
    Assert-AdminsOnly $Path
}

try {
    $StoreRoot = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) $AppName
    New-SafeFolder $StoreRoot
    $DataDir = Join-Path $StoreRoot $MySid
    $UndoDir = Join-Path $DataDir 'Undo'
    $TempDir = Join-Path $StoreRoot 'Temp'
    foreach ($d in $DataDir, $UndoDir, $TempDir) { New-SafeFolder $d }
} catch {
    Show-Message $_.Exception.Message 'OK' 'Error' | Out-Null
    return
}
$SettingsFile = Join-Path $DataDir 'settings.json'
$ReportFile = Join-Path $DataDir 'Last report.txt'

# Windows builds the engine (and the folder picker below) from their C# code here; the build
# writes its files to the temporary folder, so that must be one only administrators can change
# too, or a harmful program could swap in its own code while the build runs.
$env:TMP = $TempDir
$env:TEMP = $TempDir
try { Add-Type -Path (Join-Path $AppDir 'OwnershipEngine.cs') }
catch {
    Show-Message ("A part of $AppName is missing or damaged (OwnershipEngine.cs, next to this program). " +
        "Install it again.`n`n" + $_.Exception.Message) 'OK' 'Error' | Out-Null
    return
}

# Windows' own "pick a folder" window (the modern one)
Add-Type -TypeDefinition @"
using System;
using System.Reflection;
using System.Runtime.InteropServices;
namespace RegainOwnership
{
    // Opens a web page or file through the person's own desktop (Windows' Explorer, which never
    // has admin rights), so it opens as the person even though this program has admin rights.
    // The way Microsoft documents: find the desktop's window, ask it for its Shell object, and
    // have that object do the opening, inside Explorer.
    public static class Desktop
    {
        [ComImport, Guid("6D5140C1-7436-11CE-8034-00AA006009FA"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IServiceProvider
        {
            [PreserveSig] int QueryService(ref Guid service, ref Guid riid, [MarshalAs(UnmanagedType.Interface)] out object obj);
        }
        [ComImport, Guid("000214E2-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IShellBrowser
        {
            void GetWindow(out IntPtr hwnd);
            void ContextSensitiveHelp(bool enter);
            void InsertMenusSB(IntPtr shared, IntPtr widths);
            void SetMenuSB(IntPtr shared, IntPtr olemenu, IntPtr active);
            void RemoveMenusSB(IntPtr shared);
            void SetStatusTextSB(IntPtr text);
            void EnableModelessSB(bool enable);
            void TranslateAcceleratorSB(IntPtr msg, ushort id);
            void BrowseObject(IntPtr pidl, uint flags);
            void GetViewStateStream(uint mode, out IntPtr stream);
            void GetControlWindow(uint id, out IntPtr hwnd);
            void SendControlMsg(uint id, uint msg, IntPtr wparam, IntPtr lparam, out IntPtr result);
            void QueryActiveShellView([MarshalAs(UnmanagedType.Interface)] out IShellView view);
            void OnViewWindowActive(IShellView view);
            void SetToolbarItems(IntPtr buttons, uint count, uint flags);
        }
        [ComImport, Guid("000214E3-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IShellView
        {
            void GetWindow(out IntPtr hwnd);
            void ContextSensitiveHelp(bool enter);
            [PreserveSig] int TranslateAccelerator(IntPtr msg);
            void EnableModeless(bool enable);
            void UIActivate(uint state);
            void Refresh();
            void CreateViewWindow(IntPtr previous, IntPtr settings, IntPtr browser, IntPtr rect, out IntPtr hwnd);
            void DestroyViewWindow();
            void GetCurrentInfo(IntPtr settings);
            void AddPropertySheetPages(uint reserved, IntPtr add, IntPtr lparam);
            void SaveViewState();
            void SelectItem(IntPtr pidl, uint flags);
            void GetItemObject(uint item, ref Guid riid, [MarshalAs(UnmanagedType.IDispatch)] out object obj);
        }

        public static void Open(string target) { Open(target, 1); }

        // show: 1 = in a normal window; 0 = hidden (the checks use that)
        public static void Open(string target, int show)
        {
            Type windowsType = Type.GetTypeFromCLSID(new Guid("9BA05972-F6A8-11CF-A442-00A0C90A8F39"));   // ShellWindows
            object windows = Activator.CreateInstance(windowsType);
            // FindWindowSW(the desktop, -, SWC_DESKTOP, out window, SWFO_NEEDDISPATCH)
            object[] args = { 0, null, 8, 0, 1 };
            ParameterModifier refs = new ParameterModifier(5);
            refs[0] = true; refs[1] = true; refs[3] = true;
            object desktop = windowsType.InvokeMember("FindWindowSW", BindingFlags.InvokeMethod, null, windows, args,
                new ParameterModifier[] { refs }, null, null);
            if (desktop == null) throw new InvalidOperationException("Windows' desktop (Explorer) isn't running.");
            Guid topBrowser = new Guid("4C96BE40-915C-11CF-99D3-00AA004AE837");   // SID_STopLevelBrowser
            Guid browserId = typeof(IShellBrowser).GUID;
            object browser;
            Marshal.ThrowExceptionForHR(((IServiceProvider)desktop).QueryService(ref topBrowser, ref browserId, out browser));
            IShellView view;
            ((IShellBrowser)browser).QueryActiveShellView(out view);
            Guid dispatchId = new Guid("00020400-0000-0000-C000-000000000046");
            object background;
            view.GetItemObject(0, ref dispatchId, out background);   // SVGIO_BACKGROUND
            object shell = background.GetType().InvokeMember("Application", BindingFlags.GetProperty, null, background, null);
            shell.GetType().InvokeMember("ShellExecute", BindingFlags.InvokeMethod, null, shell,
                new object[] { target, "", "", "open", show });
        }
    }

    [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr parent);
        void SetFileTypes(uint count, IntPtr specs);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem item);
        void SetFolder(IShellItem item);
        void GetFolder(out IShellItem item);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void GetResult(out IShellItem item);
    }
    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem
    {
        void BindToHandler(IntPtr bc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem item);
        void GetDisplayName(uint form, [MarshalAs(UnmanagedType.LPWStr)] out string name);
        void GetAttributes(uint mask, out uint attributes);
        void Compare(IShellItem item, uint hint, out int order);
    }
    [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
    class FileOpenDialogClass { }

    public static class FolderPicker
    {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
        static extern void SHCreateItemFromParsingName(string path, IntPtr bc, ref Guid riid, out IShellItem item);
        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        static extern int ExtractIconEx(string file, int index, IntPtr[] large, IntPtr[] small, int count);

        // Windows' own key picture (in imageres.dll), used for the window and the shortcut
        public static IntPtr KeyIcon()
        {
            IntPtr[] large = new IntPtr[1];
            string file = Environment.ExpandEnvironmentVariables(@"%SystemRoot%\System32\imageres.dll");
            return ExtractIconEx(file, 77, large, null, 1) > 0 ? large[0] : IntPtr.Zero;
        }

        public static string Pick(IntPtr owner, string title, string start)
        {
            IFileDialog d = (IFileDialog)new FileOpenDialogClass();
            d.SetOptions(0x20 | 0x40 | 0x800);   // folders only, real folders, must exist
            d.SetTitle(title);
            d.SetOkButtonLabel("Use this folder");
            if (!string.IsNullOrEmpty(start) && System.IO.Directory.Exists(start))
            {
                try { Guid g = typeof(IShellItem).GUID; IShellItem si; SHCreateItemFromParsingName(start, IntPtr.Zero, ref g, out si); d.SetFolder(si); }
                catch { }
            }
            if (d.Show(owner) != 0) return null;
            IShellItem result;
            d.GetResult(out result);
            string path;
            result.GetDisplayName(0x80058000, out path);   // the full file-system path
            return path;
        }
    }
}
"@

# ---------------------------------------------------------------- settings

$Defaults = @{
    Ticked = @('Desktop', 'Downloads', 'Documents', 'Pictures', 'Music', 'Videos')
    Extra = @(); LeaveOut = @(); OtherAccountOk = @()
    SkipClaude = $true; SkipGit = $true
    MakeOwner = $true; AllowEdit = $true; ClearReadOnly = $true
}

function Get-SavedSettings {
    $s = @{} + $Defaults
    try {
        if (Test-Path -LiteralPath $SettingsFile) {
            $o = Get-Content -LiteralPath $SettingsFile -Raw | ConvertFrom-Json
            foreach ($p in $o.PSObject.Properties) { if ($s.ContainsKey($p.Name)) { $s[$p.Name] = $p.Value } }
        }
    } catch {}
    return $s
}

function Save-Settings {
    try {
        $s = @{
            Ticked = @($PlaceTicks.Keys | Where-Object { $PlaceTicks[$_].Checked })
            Extra = @($ExtraList.Items); LeaveOut = @($LeaveList.Items)
            OtherAccountOk = @($script:OtherAccountOk | Where-Object { $ExtraList.Items -contains $_ })
            SkipClaude = $SkipClaudeTick.Checked; SkipGit = $SkipGitTick.Checked
            MakeOwner = $OwnerTick.Checked; AllowEdit = $EditTick.Checked; ClearReadOnly = $ReadOnlyTick.Checked
        }
        if (-not (Test-Path -LiteralPath $DataDir)) { New-Item -ItemType Directory -Path $DataDir | Out-Null }
        $s | ConvertTo-Json | Set-Content -LiteralPath $SettingsFile -Encoding UTF8
    } catch {}
}

# ---------------------------------------------------------------- building the window

function New-Label([string]$Text, [switch]$Bold, [single]$Size = 10, [int]$Width = 0, [switch]$Gray) {
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $Text
    $l.AutoSize = $true
    $style = [System.Drawing.FontStyle]::Regular
    if ($Bold) { $style = [System.Drawing.FontStyle]::Bold }
    $l.Font = New-Object System.Drawing.Font('Segoe UI', $Size, $style)
    if ($Gray) { $l.ForeColor = if ($HighContrast) { [System.Drawing.SystemColors]::GrayText } else { [System.Drawing.Color]::DimGray } }
    if ($Width -gt 0) { $l.MaximumSize = New-Object System.Drawing.Size($Width, 0) }
    $l.Margin = New-Object System.Windows.Forms.Padding(3, 3, 3, 2)
    return $l
}

function New-Button([string]$Text, [switch]$Big) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $Text
    $b.AutoSize = $true
    if (-not $HighContrast) { $b.ForeColor = [System.Drawing.Color]::Black }
    $b.Padding = New-Object System.Windows.Forms.Padding(8, 2, 8, 2)
    if ($Big) {
        $b.Font = New-Object System.Drawing.Font('Segoe UI', 11, [System.Drawing.FontStyle]::Bold)
        $b.Padding = New-Object System.Windows.Forms.Padding(12, 5, 12, 5)
    }
    return $b
}

function New-Tick([string]$Text, [bool]$Checked) {
    $c = New-Object System.Windows.Forms.CheckBox
    $c.Text = $Text
    $c.AutoSize = $true
    $c.Checked = $Checked
    $c.Margin = New-Object System.Windows.Forms.Padding(3, 5, 3, 2)
    return $c
}

# A column of controls that grows to fit
function New-Stack {
    $p = New-Object System.Windows.Forms.FlowLayoutPanel
    $p.FlowDirection = 'TopDown'
    $p.WrapContents = $false
    $p.AutoSize = $true
    $p.AutoSizeMode = 'GrowAndShrink'
    $p.Margin = New-Object System.Windows.Forms.Padding(0)
    return $p
}

# A row of controls side by side
function New-Strip {
    $p = New-Object System.Windows.Forms.FlowLayoutPanel
    $p.WrapContents = $false
    $p.AutoSize = $true
    $p.AutoSizeMode = 'GrowAndShrink'
    $p.Margin = New-Object System.Windows.Forms.Padding(0, 1, 0, 1)
    foreach ($c in $args) { $p.Controls.Add($c) }
    return $p
}

# A numbered box with a bold title; returns the inside column
function New-Group([string]$Title, $Parent) {
    $box = New-Object System.Windows.Forms.GroupBox
    $box.Text = $Title
    $box.Font = New-Object System.Drawing.Font('Segoe UI', 11, [System.Drawing.FontStyle]::Bold)
    $box.AutoSize = $true
    $box.AutoSizeMode = 'GrowAndShrink'
    $box.Padding = New-Object System.Windows.Forms.Padding(10, 3, 10, 4)
    $box.Margin = New-Object System.Windows.Forms.Padding(3, 2, 10, 4)
    $inside = New-Stack
    $inside.Font = New-Object System.Drawing.Font('Segoe UI', 10)
    $inside.Dock = 'Fill'
    $box.Controls.Add($inside)
    $Parent.Controls.Add($box)
    return $inside
}

function New-List([int]$Width) {
    $l = New-Object System.Windows.Forms.ListBox
    $l.Width = $Width
    $l.Height = 46
    $l.HorizontalScrollbar = $true
    $l.IntegralHeight = $false
    return $l
}

function Format-Count([int]$N) { return '{0:N0}' -f $N }

function Get-PlainCount([int]$N, [string]$One, [string]$Many) {
    if ($N -eq 1) { return "1 $One" }
    return "$(Format-Count $N) $Many"
}

# ---- "Check for updates" (top right, as in the other DJThomas programs) opens this page,
# which has the newest version of every program
$UpdatesPage = 'https://djt1953.github.io/office-tools-and-learning-games/'

# Opens a web page as the person, without admin rights: a browser started straight from this
# program would have admin rights too. The person's own desktop opens it in their usual
# browser. If that can't be done, the page isn't opened at all (the message gives its address).
function Open-AsPerson([string]$Target) {
    [RegainOwnership.Desktop]::Open($Target)
}

function Open-UpdatesPage {
    try {
        Open-AsPerson $UpdatesPage
        $statusLabel.Text = 'The page with the newest version is opening in your web browser.'
    } catch {
        Show-Message ("The web browser could not be opened. To check for a newer version, go to:`n`n$UpdatesPage") | Out-Null
    }
}

$Settings = Get-SavedSettings

# A problem inside a button's work gets a plain message and the window stays open, instead
# of Windows' technical "Unhandled exception" box. (Must be set before the window is made.)
function Show-ClickProblem($Exception) {
    Show-Message ("Something went wrong: $($Exception.Message)`n`nThe window stays open, so you can try again.") 'OK' 'Error' | Out-Null
}
try {
    [System.Windows.Forms.Application]::SetUnhandledExceptionMode([System.Windows.Forms.UnhandledExceptionMode]::CatchException)
    [System.Windows.Forms.Application]::add_ThreadException({ param($s, $e) try { Show-ClickProblem $e.Exception } catch {} })
} catch {}

$form = New-Object System.Windows.Forms.Form
$form.Text = "$AppName $AppVersion"
$form.Font = New-Object System.Drawing.Font('Segoe UI', 10)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.AutoSize = $true
$form.AutoSizeMode = 'GrowAndShrink'
$form.Padding = New-Object System.Windows.Forms.Padding(10)
# The app's own icon (a folder with a key); Windows' key picture if the file is missing
$iconFile = Join-Path $AppDir "$AppName.ico"
try {
    if (Test-Path -LiteralPath $iconFile) { $form.Icon = New-Object System.Drawing.Icon($iconFile) }
    else { $h = [RegainOwnership.FolderPicker]::KeyIcon(); if ($h -ne [IntPtr]::Zero) { $form.Icon = [System.Drawing.Icon]::FromHandle($h) } }
} catch {}

$page = New-Stack
$form.Controls.Add($page)
# The heading on the left, "Check for updates" in the right corner
$titleRow = New-Object System.Windows.Forms.TableLayoutPanel
$titleRow.ColumnCount = 2
$titleRow.RowCount = 1
$titleRow.AutoSize = $true
$titleRow.AutoSizeMode = 'GrowAndShrink'
$titleRow.Dock = 'Fill'   # as wide as the widest part of the page
$titleRow.Margin = New-Object System.Windows.Forms.Padding(0)
[void]$titleRow.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle('Percent', 100)))
[void]$titleRow.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle('AutoSize')))
$titleRow.Controls.Add((New-Label 'Make your own files yours again' -Bold -Size 13), 0, 0)
$updatesBtn = New-Button 'Check for updates'
$updatesBtn.Anchor = 'Top, Right'
$updatesBtn.Margin = New-Object System.Windows.Forms.Padding(3, 0, 3, 0)
$updatesBtn.Add_Click({ Open-UpdatesPage })
$titleRow.Controls.Add($updatesBtn, 1, 0)
$page.Controls.Add($titleRow)
$page.Controls.Add((New-Label ("For $($MyName): you become the owner, you can open and change everything, " +
    "and Read-only goes. It can all be undone.") -Width 1060))

$columns = New-Object System.Windows.Forms.FlowLayoutPanel
$columns.WrapContents = $false
$columns.AutoSize = $true
$columns.Margin = New-Object System.Windows.Forms.Padding(0, 4, 0, 0)
$page.Controls.Add($columns)
$left = New-Stack
$right = New-Stack
$columns.Controls.Add($left)
$columns.Controls.Add($right)

# ---- 1. folders
$g1 = New-Group '1.  Pick the folders to fix' $left
$placeGrid = New-Object System.Windows.Forms.TableLayoutPanel
$placeGrid.ColumnCount = 2
$placeGrid.AutoSize = $true
$placeGrid.Margin = New-Object System.Windows.Forms.Padding(0)
$PlaceTicks = [ordered]@{}
$row = 0
foreach ($name in @($Places.Keys)) {
    $path = [string]$Places[$name]
    $there = $path -and (Test-Path -LiteralPath $path -PathType Container)
    $tick = New-Tick $name ($there -and ($Settings.Ticked -contains $name))
    $tick.Tag = $path
    $tick.AutoSize = $false
    $tick.Width = 110
    $tick.Height = 20
    $tick.Margin = New-Object System.Windows.Forms.Padding(3, 0, 3, 0)
    $note = if ($there) { $path } else { "(not on this PC)" }
    $tick.Enabled = [bool]$there
    $placeGrid.RowCount = $row + 1
    $placeGrid.Controls.Add($tick, 0, $row)
    # A set width, so a long path (OneDrive's can be) ends in "..." instead of widening the window
    $noteLabel = New-Label $note -Gray -Size 9
    $noteLabel.AutoSize = $false
    $noteLabel.AutoEllipsis = $true
    $noteLabel.Size = New-Object System.Drawing.Size(350, 18)
    $noteLabel.Margin = New-Object System.Windows.Forms.Padding(3, 3, 3, 0)
    $placeGrid.Controls.Add($noteLabel, 1, $row)
    $PlaceTicks[$name] = $tick
    $row++
}
$g1.Controls.Add($placeGrid)
$g1.Controls.Add((New-Label 'Other folders to fix:' -Size 10))
$ExtraList = New-List 470
foreach ($p in @($Settings.Extra)) { if ($p) { [void]$ExtraList.Items.Add([string]$p) } }
# Added folders inside another account's user folder that the person said Yes to
$script:OtherAccountOk = @(@($Settings.OtherAccountOk) | Where-Object { $_ } | ForEach-Object { [string]$_ })
$g1.Controls.Add($ExtraList)
$addBtn = New-Button 'Add another folder...'
$removeBtn = New-Button 'Remove the picked folder'
$g1.Controls.Add((New-Strip $addBtn $removeBtn))

# ---- 2. leave alone
$g2 = New-Group '2.  Leave these alone' $left
$SkipClaudeTick = New-Tick 'Folders with "Claude" in the name' ([bool]$Settings.SkipClaude)
$SkipGitTick = New-Tick 'Git projects (folders that hold a .git folder)' ([bool]$Settings.SkipGit)
$g2.Controls.Add($SkipClaudeTick)
$g2.Controls.Add($SkipGitTick)
$g2.Controls.Add((New-Label 'Links to other places (shortcut folders) are never followed.' -Gray -Size 9))
$g2.Controls.Add((New-Label 'Also leave alone these folders, and everything in them:' -Size 10))
$LeaveList = New-List 470
foreach ($p in @($Settings.LeaveOut)) { if ($p) { [void]$LeaveList.Items.Add([string]$p) } }
$g2.Controls.Add($LeaveList)
$leaveBtn = New-Button 'Leave out a folder...'
$unleaveBtn = New-Button 'Remove the picked folder'
$g2.Controls.Add((New-Strip $leaveBtn $unleaveBtn))

# ---- 3. what to change
$g3 = New-Group '3.  What to change' $right
$OwnerTick = New-Tick 'Make me the owner' ([bool]$Settings.MakeOwner)
$EditTick = New-Tick 'Let me open and change everything (full control)' ([bool]$Settings.AllowEdit)
$ReadOnlyTick = New-Tick 'Turn off Read-only on files' ([bool]$Settings.ClearReadOnly)
$g3.Controls.Add($OwnerTick)
$g3.Controls.Add($EditTick)
$g3.Controls.Add($ReadOnlyTick)

# ---- 4. check and fix
$g4 = New-Group '4.  Check, then fix' $right
$checkBtn = New-Button 'Check (changes nothing)' -Big
$fixBtn = New-Button 'Fix them' -Big
$stopBtn = New-Button 'Stop' -Big
$stopBtn.Enabled = $false
$g4.Controls.Add((New-Strip $checkBtn $fixBtn $stopBtn))
$bar = New-Object System.Windows.Forms.ProgressBar
$bar.Style = 'Blocks'
$bar.Value = 0
$bar.Width = 520
$bar.Height = 14
$g4.Controls.Add($bar)
$statusLabel = New-Label 'Click "Check" to see what needs fixing. It changes nothing.' -Bold
# Room for two lines from the start, so the window doesn't grow while counts get long
$statusLabel.AutoSize = $false
$statusLabel.AutoEllipsis = $true   # anything longer (a very long folder name) ends in "..."
$statusLabel.Size = New-Object System.Drawing.Size(520, 38)
$g4.Controls.Add($statusLabel)
$nowLabel = New-Label '' -Gray -Size 9
$nowLabel.AutoSize = $false
$nowLabel.AutoEllipsis = $true
$nowLabel.Width = 520
$nowLabel.Height = 20
$g4.Controls.Add($nowLabel)
$resultsBox = New-Object System.Windows.Forms.TextBox
$resultsBox.Multiline = $true
$resultsBox.ReadOnly = $true
$resultsBox.ScrollBars = 'Vertical'
$resultsBox.BackColor = [System.Drawing.SystemColors]::Window
$resultsBox.Font = New-Object System.Drawing.Font('Consolas', 10)
$resultsBox.Width = 520
$resultsBox.Height = 122
$g4.Controls.Add($resultsBox)

# ---- 5. undo
$g5 = New-Group '5.  Changed your mind?' $right
$undoBtn = New-Button 'Undo the last fix' -Big
$listBtn = New-Button 'Show the full list'
$g5.Controls.Add((New-Strip $undoBtn $listBtn))
$undoLabel = New-Label '' -Gray -Width 520
$g5.Controls.Add($undoLabel)

# ---------------------------------------------------------------- what the buttons do

function Select-Folder([string]$Title) {
    $start = $Places.Desktop
    try { return [RegainOwnership.FolderPicker]::Pick($form.Handle, $Title, $start) }
    catch {
        $d = New-Object System.Windows.Forms.FolderBrowserDialog
        $d.Description = $Title
        if ($d.ShowDialog($form) -eq 'OK') { return $d.SelectedPath }
        return $null
    }
}

# When a folder is inside someone else's user folder (C:\Users\<them>\...), returns that
# user folder; otherwise nothing
function Get-OtherPersonFolder([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    if (-not $full.StartsWith($ProfilesFolder + '\', [StringComparison]::OrdinalIgnoreCase)) { return $null }
    $top = $ProfilesFolder + '\' + ($full.Substring($ProfilesFolder.Length + 1) -split '\\')[0]
    if ($top -ieq $MyProfile) { return $null }
    return $top
}

function Get-LastUndoFile {
    if (-not (Test-Path -LiteralPath $UndoDir)) { return $null }
    # The newest by when the fix began (undo lists are made when a fix starts)
    return Get-ChildItem -LiteralPath $UndoDir -Filter 'Fix *.txt' -File |
        Where-Object { $_.Name -notlike '* - put back.txt' } |
        Sort-Object CreationTimeUtc, Name -Descending | Select-Object -First 1
}

function Update-UndoLabel {
    $f = Get-LastUndoFile
    if (-not $f) { $undoLabel.Text = 'Nothing to undo yet: no fix has been done here for you.'; return }
    $n = 0
    try { $n = [RegainOwnership.Job]::CountUndoLines($f.FullName) } catch {}
    $undoLabel.Text = 'Last fix: ' + $f.CreationTime.ToString('MMMM d, yyyy, h:mm tt') + ' (' + (Get-PlainCount $n 'item' 'items') + ' changed)'
}

function Get-ChosenFolders {
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($t in $PlaceTicks.Values) { if ($t.Checked -and $t.Enabled) { $list.Add([string]$t.Tag) } }
    foreach ($p in $ExtraList.Items) { $list.Add([string]$p) }
    # The same folder twice is listed once. (A folder inside another chosen one stays on the
    # list: it may be a link to somewhere else, which only picking it leads to. The engine
    # goes through each real folder once, so nothing is counted twice.)
    $seen = @{}
    return @($list | Where-Object { $k = $_.TrimEnd('\').ToLowerInvariant(); if ($seen[$k]) { $false } else { $seen[$k] = $true; $true } })
}

function Test-ReadyToRun {
    if ((Get-ChosenFolders).Count -eq 0) {
        Show-Message 'Tick at least one folder in step 1 first, or add one with "Add another folder...".' | Out-Null
        return $false
    }
    if (-not ($OwnerTick.Checked -or $EditTick.Checked -or $ReadOnlyTick.Checked)) {
        Show-Message 'Tick at least one change in step 3 first.' | Out-Null
        return $false
    }
    return $true
}

function Set-Running([bool]$Running) {
    foreach ($b in @($checkBtn, $fixBtn, $undoBtn, $addBtn, $removeBtn, $leaveBtn, $unleaveBtn, $listBtn)) { $b.Enabled = -not $Running }
    # The choices in steps 1 to 3 are read when the work starts, so changing them part way
    # would look like it does something when it doesn't. (Ticks already off stay off.)
    foreach ($box in @($g1.Parent, $g2.Parent, $g3.Parent)) { $box.Enabled = -not $Running }
    $stopBtn.Enabled = $Running
    # A moving bar while working (how long can't be known ahead); an empty one otherwise
    if ($Running) { $bar.Style = 'Marquee'; $bar.MarqueeAnimationSpeed = 30 }
    else { $bar.Style = 'Blocks'; $bar.Value = 0 }
    $form.UseWaitCursor = $false
}

function Start-Work([RegainOwnership.JobKind]$Kind, [string]$UndoFile) {
    $job = New-Object RegainOwnership.Job
    $job.Kind = $Kind
    $job.UserSid = $MySid
    $job.ProfilesFolder = $ProfilesFolder
    $job.UserProfile = $MyProfile
    foreach ($f in Get-ChosenFolders) { $job.Folders.Add($f) }
    foreach ($f in $LeaveList.Items) { $job.LeaveOut.Add([string]$f) }
    foreach ($f in $script:OtherAccountOk) { $job.OtherAccountOk.Add([string]$f) }
    $job.SkipClaude = $SkipClaudeTick.Checked
    $job.SkipGit = $SkipGitTick.Checked
    $job.MakeOwner = $OwnerTick.Checked
    $job.AllowEdit = $EditTick.Checked
    $job.ClearReadOnly = $ReadOnlyTick.Checked
    if ($Kind -eq 'Fix') {
        # A name no other fix has, so one undo list can never replace another
        $stamp = Get-Date -Format 'yyyy-MM-dd HHmmss fff'
        $name = "Fix $stamp.txt"; $n = 2
        while ((Test-Path -LiteralPath (Join-Path $UndoDir $name)) -or (Test-Path -LiteralPath (Join-Path $UndoDir "Fix $stamp - put back.txt"))) {
            $name = "Fix $stamp ($n).txt"; $n++
        }
        $job.UndoFile = Join-Path $UndoDir $name
    }
    if ($Kind -eq 'Undo') { $job.UndoFile = $UndoFile }
    $script:Job = $job
    $resultsBox.Text = ''
    $statusLabel.Text = switch ($Kind) { 'Check' { 'Checking...' } 'Fix' { 'Fixing...' } default { 'Putting things back...' } }
    Set-Running $true
    $job.Start()
    $timer.Start()
}

function Show-Progress {
    $j = $script:Job
    if (-not $j) { return }
    $seen = (Get-PlainCount $j.FoldersSeen 'folder' 'folders') + ' and ' + (Get-PlainCount $j.FilesSeen 'file' 'files')
    switch ($j.Kind) {
        'Check' { $statusLabel.Text = "Checking... $seen so far. $(Format-Count $j.ChangedCount) need fixing." }
        'Fix'   { $statusLabel.Text = "Fixing... $seen so far. $(Format-Count $j.ChangedCount) changed." }
        'Undo'  { $statusLabel.Text = "Putting things back... $(Format-Count $j.PutBack) done." }
    }
    $nowLabel.Text = $j.Now
}

function Get-ResultsText($j) {
    $lines = New-Object System.Collections.Generic.List[string]
    $took = [int]($j.FinishedAt - $j.StartedAt).TotalSeconds
    if ($j.FatalError) { $lines.Add("It stopped: $($j.FatalError)"); $lines.Add('') }
    if ($j.Stopped) { $lines.Add('Stopped before the end, as asked.'); $lines.Add('') }
    if ($j.Kind -eq 'Undo') {
        $lines.Add("Put back $(Get-PlainCount $j.PutBack 'item' 'items') the way they were before the fix.")
    } else {
        $verb = if ($j.Kind -eq 'Check') { 'Checked' } else { 'Went through' }
        $lines.Add("$verb $(Get-PlainCount $j.FoldersSeen 'folder' 'folders') and $(Get-PlainCount $j.FilesSeen 'file' 'files') in $took seconds.")
        $lines.Add('')
        if ($j.Kind -eq 'Check') { $head = 'Need'; $lines.Add('What needs changing:') } else { $head = 'Got'; $lines.Add('What was changed:') }
        $lines.Add(('  {0,-34}{1,10}' -f "$head you as the owner", (Format-Count $j.OwnerCount)))
        $lines.Add(('  {0,-34}{1,10}' -f "$head you added, to open and edit", (Format-Count $j.AccessCount)))
        if ($j.DeniesRemoved -gt 0) { $lines.Add(('  {0,-34}{1,10}' -f '  ("deny" blocks taken away)', (Format-Count $j.DeniesRemoved))) }
        $lines.Add(('  {0,-34}{1,10}' -f 'Read-only files', (Format-Count $j.ReadOnlyCount)))
        $lines.Add(('  {0,-34}{1,10}' -f 'Already fine', (Format-Count $j.AlreadyFine)))
        $lines.Add(('  {0,-34}{1,10}' -f 'Left alone (whole folders, links)', (Format-Count $j.LeftAloneCount)))
        if ($j.NoPermissionsDrive -gt 0) {
            $lines.Add('')
            $lines.Add('One or more folders are on a drive that has no owners or permissions')
            $lines.Add('(like most USB sticks), so only Read-only was looked at there.')
        }
    }
    if ($j.ProblemCount -gt 0) {
        $lines.Add('')
        $lines.Add("$(Get-PlainCount $j.ProblemCount 'item' 'items') couldn't be done. Click ""Show the full list"" to see which.")
    }
    if ($j.Kind -eq 'Check' -and -not $j.FatalError) {
        $lines.Add('')
        if ($j.ChangedCount -gt 0) { $lines.Add('Click "Fix them" to make these changes.') } else { $lines.Add('Nothing needs fixing.') }
    }
    if ($j.Kind -eq 'Fix' -and $j.ChangedCount -gt 0) {
        $lines.Add('')
        $lines.Add('The old settings were saved. "Undo the last fix" puts them back.')
    }
    return ($lines -join "`r`n")
}

function Save-Report($j, [string]$Text) {
    try {
        $sb = New-Object System.Text.StringBuilder
        [void]$sb.AppendLine("$AppName - $($j.Kind) on " + (Get-Date).ToString('MMMM d, yyyy, h:mm tt') + " for $MyName")
        [void]$sb.AppendLine('')
        [void]$sb.AppendLine('Folders: ' + (($j.Folders) -join '; '))
        [void]$sb.AppendLine('')
        [void]$sb.AppendLine($Text)
        [void]$sb.AppendLine('')
        [void]$sb.AppendLine('---- Left alone (' + (Format-Count $j.LeftAloneCount) + ')')
        foreach ($l in $j.LeftAloneList) { [void]$sb.AppendLine($l) }
        [void]$sb.AppendLine('')
        [void]$sb.AppendLine("---- Couldn't be done (" + (Format-Count $j.ProblemCount) + ')')
        foreach ($l in $j.ProblemList) { [void]$sb.AppendLine($l) }
        [System.IO.File]::WriteAllText($ReportFile, $sb.ToString(), (New-Object System.Text.UTF8Encoding($true)))
    } catch {
        $why = $_.Exception.Message   # read first: the catch below would replace $_
        # Never leave an older list behind to be shown as this one's
        try { [System.IO.File]::Delete($ReportFile) } catch {}
        $resultsBox.AppendText("`r`n`r`nThe full list couldn't be saved: $why")
    }
}

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 250
$timer.Add_Tick({
    $j = $script:Job
    if (-not $j) { $timer.Stop(); return }
    if (-not $j.Finished) { Show-Progress; return }
    $timer.Stop()
    Set-Running $false
    $nowLabel.Text = ''
    $text = Get-ResultsText $j
    $resultsBox.Text = $text
    $statusLabel.Text = switch ($j.Kind) {
        'Check' { if ($j.ChangedCount -gt 0) { "Check done: $(Get-PlainCount $j.ChangedCount 'item needs' 'items need') fixing." } else { 'Check done: nothing needs fixing.' } }
        'Fix'   { "Fix done: $(Get-PlainCount $j.ChangedCount 'item' 'items') changed." }
        'Undo'  { "Undo done: $(Get-PlainCount $j.PutBack 'item' 'items') put back." }
    }
    if ($j.FatalError) { $statusLabel.Text = 'It stopped early. See below.' }
    Save-Report $j $text
    Update-UndoLabel
})

$addBtn.Add_Click({
    $p = Select-Folder 'Pick a folder to fix (everything inside it is fixed too)'
    if (-not $p) { $statusLabel.Text = 'No folder was added.'; return }
    $why = [RegainOwnership.Job]::TooRisky($p, $ProfilesFolder)
    if ($why) { Show-Message "That folder can't be fixed:`n`n$p`n`n$why" 'OK' 'Warning' | Out-Null; return }
    foreach ($i in $ExtraList.Items) { if ([string]$i -ieq $p) { $statusLabel.Text = "That folder is already on the list."; return } }
    $other = Get-OtherPersonFolder $p
    if ($other) {
        # (A fix never takes access away: the others keep what they have; only the owner changes.)
        if ($other -ieq (Join-Path $ProfilesFolder 'Public')) {
            $msg = "This folder is in the Public folder, which everyone on this PC shares ($other).`n`n" +
                "Fixing it makes you the owner of the files in it. Everyone else keeps the access they have now.`n`n" +
                "Add it anyway?"
        } else {
            $msg = "This folder is inside another account's user folder ($other).`n`n" +
                "Fixing it makes you the owner of that account's files there (it keeps the access it has now). " +
                "Only do this if you're sure those files should be yours.`n`n" +
                "Add it anyway?"
        }
        if ((Show-Message $msg 'YesNo' 'Warning') -ne 'Yes') { $statusLabel.Text = 'No folder was added.'; return }
        $script:OtherAccountOk = @($script:OtherAccountOk) + $p
    }
    [void]$ExtraList.Items.Add($p)
    $ExtraList.SelectedIndex = $ExtraList.Items.Count - 1
    $statusLabel.Text = "Added $p"
    Save-Settings
})

$removeBtn.Add_Click({
    if ($ExtraList.SelectedIndex -lt 0) {
        $msg = if ($ExtraList.Items.Count -eq 0) { 'There are no added folders to remove.' } else { 'Click a folder in the "Other folders to fix" list first, then click Remove.' }
        Show-Message $msg | Out-Null; return
    }
    $p = $ExtraList.SelectedItem
    $ExtraList.Items.RemoveAt($ExtraList.SelectedIndex)
    $statusLabel.Text = "Removed $p"
    Save-Settings
})

$leaveBtn.Add_Click({
    $p = Select-Folder 'Pick a folder to leave alone (with everything inside it)'
    if (-not $p) { $statusLabel.Text = 'No folder was added to the leave-alone list.'; return }
    foreach ($i in $LeaveList.Items) { if ([string]$i -ieq $p) { $statusLabel.Text = 'That folder is already left alone.'; return } }
    [void]$LeaveList.Items.Add($p)
    $LeaveList.SelectedIndex = $LeaveList.Items.Count - 1
    $statusLabel.Text = "Will leave alone $p"
    Save-Settings
})

$unleaveBtn.Add_Click({
    if ($LeaveList.SelectedIndex -lt 0) {
        $msg = if ($LeaveList.Items.Count -eq 0) { 'The leave-alone list is empty.' } else { 'Click a folder in the leave-alone list first, then click Remove.' }
        Show-Message $msg | Out-Null; return
    }
    $p = $LeaveList.SelectedItem
    $LeaveList.Items.RemoveAt($LeaveList.SelectedIndex)
    $statusLabel.Text = "Taken off the leave-alone list: $p"
    Save-Settings
})

$checkBtn.Add_Click({
    if (-not (Test-ReadyToRun)) { return }
    Save-Settings
    Start-Work 'Check' $null
})

$fixBtn.Add_Click({
    if (-not (Test-ReadyToRun)) { return }
    $changes = @()
    if ($OwnerTick.Checked) { $changes += '   - make you the owner' }
    if ($EditTick.Checked) { $changes += '   - let you open and change everything' }
    if ($ReadOnlyTick.Checked) { $changes += '   - turn off Read-only on files' }
    $alone = @()
    if ($SkipClaudeTick.Checked) { $alone += 'folders with "Claude" in the name' }
    if ($SkipGitTick.Checked) { $alone += 'Git projects' }
    $alone += 'links'
    if ($LeaveList.Items.Count -gt 0) { $alone += (Get-PlainCount $LeaveList.Items.Count 'folder' 'folders') + ' on your list' }
    # A folder in another account's user folder is marked, so it can't slip by unnoticed.
    # A long list is cut short, so the question and its buttons still fit on the screen.
    $chosen = @(Get-ChosenFolders)
    $shown = @($chosen | Select-Object -First 10 | ForEach-Object {
        $o = Get-OtherPersonFolder $_
        if ($o) { "$_   (another account's: $o)" } else { $_ }
    })
    if ($chosen.Count -gt 10) { $shown += "...and $($chosen.Count - 10) more (all listed in step 1)" }
    $folders = $shown -join "`n   "
    $msg = "Before you start, save your work and close your other programs, especially ones that " +
        "change files: Word or Excel, photo and video editors, and backup or sync programs such as " +
        "OneDrive, Dropbox or Google Drive.`n`n" +
        "Fix these folders, and everything inside them, for $($MyName)?`n`n   $folders`n`n" +
        ($changes -join "`n") + "`n`nLeft alone: " + ($alone -join ', ') + ".`n`n" +
        'The old settings are saved first, so "Undo the last fix" can put everything back.'
    if ((Show-Message $msg 'YesNo' 'Question') -ne 'Yes') { $statusLabel.Text = 'Nothing was changed.'; return }
    Save-Settings
    Start-Work 'Fix' $null
})

$stopBtn.Add_Click({
    if ($script:Job -and -not $script:Job.Finished) {
        $script:Job.StopAsked = $true
        $statusLabel.Text = 'Stopping...'
    }
})

$undoBtn.Add_Click({
    $f = Get-LastUndoFile
    if (-not $f) { Show-Message "There's nothing to undo: no fix has been done here for $MyName." | Out-Null; return }
    $n = 0
    try { $n = [RegainOwnership.Job]::CountUndoLines($f.FullName) } catch {}
    $when = $f.CreationTime.ToString('MMMM d, yyyy, h:mm tt')
    $msg = "Put back the owners, permissions and Read-only marks that the fix on $when changed ($(Get-PlainCount $n 'item' 'items'))?"
    if ((Show-Message $msg 'YesNo' 'Question') -ne 'Yes') { $statusLabel.Text = 'Nothing was changed.'; return }
    Start-Work 'Undo' $f.FullName
})

$listBtn.Add_Click({
    if (-not (Test-Path -LiteralPath $ReportFile)) { Show-Message 'Click "Check" or "Fix them" first. The full list is made then.' | Out-Null; return }
    Show-FullList
})

# The full list in a window of the program's own (not handed to another program, which
# would then run with admin rights too)
function Show-FullList {
    $w = New-Object System.Windows.Forms.Form
    $w.Text = "$AppName - the full list"
    $w.Font = $form.Font
    $w.Icon = $form.Icon
    $w.StartPosition = 'CenterParent'
    $room = [System.Windows.Forms.Screen]::FromControl($form).WorkingArea
    $w.Size = New-Object System.Drawing.Size([Math]::Min(980, $room.Width), [Math]::Min(600, $room.Height))
    $box = New-Object System.Windows.Forms.TextBox
    $box.Multiline = $true
    $box.ReadOnly = $true
    $box.WordWrap = $false
    $box.ScrollBars = 'Both'
    $box.BackColor = [System.Drawing.SystemColors]::Window
    $box.Font = New-Object System.Drawing.Font('Consolas', 10)
    $box.Dock = 'Fill'
    $box.Text = [IO.File]::ReadAllText($ReportFile)
    $closeBtn = New-Button 'Close' -Big
    $closeBtn.Add_Click({ $w.Close() })
    $bottom = New-Object System.Windows.Forms.FlowLayoutPanel
    $bottom.Dock = 'Bottom'
    $bottom.FlowDirection = 'RightToLeft'
    $bottom.AutoSize = $true
    $bottom.Controls.Add($closeBtn)
    $w.Controls.Add($box)
    $w.Controls.Add($bottom)
    $w.CancelButton = $closeBtn
    $w.Add_Shown({ $box.SelectionLength = 0; $closeBtn.Focus() })
    $statusLabel.Text = 'The full list is open in its own window.'
    [void]$w.ShowDialog($form)
}

# Windows enlarges this window on laptops set to large display scaling, which leaves less room:
# 1920 x 1080 at 150% has 1280 x 672 above the taskbar, and the window is made to fit that.
# On a screen with even less room it gets scroll bars and sits at the top, so the title bar
# and every button can always be reached. Returns $true when it had to shrink.
function Set-FitToScreen($Window, [System.Drawing.Rectangle]$Area) {
    # Read the size first: turning AutoSize off puts the window back to Windows' default size
    $w = $Window.Width; $h = $Window.Height
    if ($w -le $Area.Width -and $h -le $Area.Height) { return $false }
    if ($h -gt $Area.Height) { $w += [System.Windows.Forms.SystemInformation]::VerticalScrollBarWidth }
    $Window.AutoSize = $false
    $Window.AutoScroll = $true
    $Window.Size = New-Object System.Drawing.Size([Math]::Min($w, $Area.Width), [Math]::Min($h, $Area.Height))
    $Window.Location = New-Object System.Drawing.Point(($Area.X + [int](($Area.Width - $Window.Width) / 2)), $Area.Y)
    # Start at the top (Windows would otherwise scroll to the box that has the focus)
    $Window.ActiveControl = $null
    $Window.AutoScrollPosition = New-Object System.Drawing.Point(0, 0)
    return $true
}
$form.Add_Shown({ [void](Set-FitToScreen $form ([System.Windows.Forms.Screen]::FromControl($form).WorkingArea)) })

foreach ($t in @($SkipClaudeTick, $SkipGitTick, $OwnerTick, $EditTick, $ReadOnlyTick) + @($PlaceTicks.Values)) {
    $t.Add_CheckedChanged({ Save-Settings })
}

$form.Add_FormClosing({
    param($s, $e)
    $j = $script:Job
    if ($j -and -not $j.Finished) {
        if ((Show-Message 'The work is still going on. Stop it and close?' 'YesNo' 'Question') -ne 'Yes') { $e.Cancel = $true; return }
        $j.StopAsked = $true
        $until = (Get-Date).AddSeconds(10)
        while (-not $j.Finished -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 100 }
    }
})

Update-UndoLabel
[void]$form.ShowDialog()
