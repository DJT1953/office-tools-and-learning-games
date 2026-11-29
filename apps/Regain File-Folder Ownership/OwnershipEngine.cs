// OwnershipEngine.cs - the part of Regain File-Folder Ownership that does the work.
// It walks the chosen folders and, for every folder and file in them:
//   - makes the chosen person the owner,
//   - gives that person full control (and takes away "deny" entries that would lock them out),
//   - turns off Read-only on files.
// Before each change it writes the old owner, permissions and Read-only mark to an undo list,
// so everything can be put back exactly.
//
// It uses Windows' backup and restore rights (admins have them), so it can read and fix files
// nobody is currently allowed to open. Because that power could be turned against the PC, it
// never trusts a path by its name alone:
//   - every folder and file is opened once, and that open handle is checked before anything
//     changes: it must still be inside the chosen folder (a folder swapped for a link to
//     Windows mid-run is caught), it must not be a link, and a file must not have other
//     names (hard links) that could be somewhere else;
//   - the chosen folder itself is checked where it really leads, not only by its name;
//   - Undo changes a file only if it is the very same file the fix changed (its file id).
// The rights are switched on only on the worker thread, only while the work runs.
// Written for C# 5 (Windows PowerShell 5.1 compiles it).
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

namespace RegainOwnership
{
    public enum JobKind { Check, Fix, Undo }

    // One name in a folder listing
    public struct FolderEntry
    {
        public string Name;
        public uint Attributes;
        public uint ReparseTag;
    }

    // What Windows says about one opened folder or file
    public struct ItemInfo
    {
        public uint Attributes;
        public uint ReparseTag;
        public uint Links;
        public string FileId;     // volume serial number and file number: the same for the same file, always
    }

    public class Job
    {
        // ---- What to do (set before Start)
        public JobKind Kind = JobKind.Check;
        public string UserSid;                                  // who becomes the owner and gets access
        public string ProfilesFolder;                           // where accounts' user folders are (C:\Users)
        public string UserProfile;                              // this person's own user folder
        public List<string> Folders = new List<string>();       // the chosen folders
        public List<string> LeaveOut = new List<string>();      // folders left alone, with everything in them
        public List<string> OtherAccountOk = new List<string>(); // chosen folders in another account the person agreed to
        public bool MakeOwner = true;
        public bool AllowEdit = true;
        public bool ClearReadOnly = true;
        public bool SkipClaude = true;                          // folders with "claude" in the name
        public bool SkipGit = true;                             // folders that hold a .git folder or file
        public string UndoFile;                                 // Fix: written; Undo: read
        public Action<string> AfterListing;                     // for the checks only: called after a folder is listed

        // ---- Progress (read by the window while the work goes on)
        public volatile bool StopAsked;
        public volatile bool Finished;
        public volatile bool Stopped;
        public volatile string Now = "";
        public volatile string FatalError;
        public int FoldersSeen, FilesSeen, OwnerCount, AccessCount, DeniesRemoved, ReadOnlyCount;
        public int ChangedCount, AlreadyFine, LeftAloneCount, ProblemCount, PutBack, NoPermissionsDrive;
        public DateTime StartedAt, FinishedAt;

        const int ListCap = 5000;
        readonly object listLock = new object();
        readonly List<string> leftAlone = new List<string>();
        readonly List<string> problems = new List<string>();
        StreamWriter undo;
        bool madeUndoFile;
        SecurityIdentifier user;
        bool drivePermissions = true;   // false on drives without owners and permissions (most USB sticks)
        string realTop;                 // where the chosen folder being walked really is
        // Folders already gone through in this job (by file id), so a chosen folder inside
        // another one is gone through once: Check then counts each file once, as Fix changes it
        readonly HashSet<string> visitedFolders = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        public string[] LeftAloneList { get { lock (listLock) return leftAlone.ToArray(); } }
        public string[] ProblemList { get { lock (listLock) return problems.ToArray(); } }

        public void Start()
        {
            Thread t = new Thread(Run);
            t.IsBackground = true;
            t.Start();
        }

        // Does the whole job on the calling thread (the checks use this)
        public void Run()
        {
            StartedAt = DateTime.Now;
            bool rightsOn = false;
            try
            {
                Native.BeginAdminRights();
                rightsOn = true;
                user = new SecurityIdentifier(UserSid);
                if (Kind == JobKind.Undo) { RunUndo(); return; }
                if (Kind == JobKind.Fix)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(UndoFile));
                    // CreateNew: an existing undo list is never written over (that would lose a fix's old settings)
                    undo = new StreamWriter(new FileStream(UndoFile, FileMode.CreateNew, FileAccess.Write, FileShare.Read), new UTF8Encoding(false));
                    madeUndoFile = true;
                    undo.AutoFlush = true;   // each line reaches the file before its change is made
                    undo.WriteLine("# Regain File-Folder Ownership undo list");
                    undo.WriteLine("# person: " + UserSid);
                    undo.WriteLine("# Each line: old owner and permissions (SDDL, or - on a drive without them), was Read-only (1/0), D/F/T, file id, path");
                }
                foreach (string folder in Folders)
                {
                    if (StopAsked) break;
                    Walk(folder);
                }
            }
            catch (Exception ex) { FatalError = ex.Message; }
            finally
            {
                // Nothing here may throw: this runs on its own thread, where an error would close
                // the whole program without a word, and the window waits for Finished below
                if (rightsOn) { try { Native.EndAdminRights(); } catch { } }
                try { if (undo != null) { undo.Flush(); undo.Dispose(); } }
                catch (Exception ex) { if (FatalError == null) FatalError = "The undo list couldn't be finished: " + ex.Message; }
                undo = null;
                // A fix that changed nothing leaves no undo list, so "Undo the last fix" means the last real one
                // (only a list this job made itself is ever removed; one a virus scanner holds just stays, empty)
                try
                {
                    if (madeUndoFile && Kind == JobKind.Fix && ChangedCount == 0 && ProblemCount == 0 && File.Exists(UndoFile))
                    {
                        File.Delete(UndoFile);
                        UndoFile = null;
                    }
                }
                catch { }
                Stopped = StopAsked;
                FinishedAt = DateTime.Now;
                Now = "";
                Finished = true;
            }
        }

        // ---------------------------------------------------------------- walking the folders

        void Walk(string folder)
        {
            string top;
            try { top = Path.GetFullPath(folder); }
            catch (Exception ex) { Problem(folder, ex.Message); return; }
            if (top.Length > 3) top = top.TrimEnd('\\');
            string why = TooRisky(top, ProfilesFolder);
            if (why != null) { Problem(top, why); return; }

            // Where the chosen folder really is, if its name is a link
            string real;
            using (SafeFileHandle probe = Native.Open(top, Native.FILE_READ_ATTRIBUTES, true))
            {
                if (probe.IsInvalid)
                {
                    int err = Marshal.GetLastWin32Error();
                    Problem(top, err == 2 || err == 3 ? "This folder isn't there." : Native.ErrorText(err));
                    return;
                }
                try { real = Native.FinalPath(probe); }
                catch (Exception ex) { Problem(top, "Couldn't tell where this folder really is: " + ex.Message); return; }
            }
            if (!string.Equals(real, top, StringComparison.OrdinalIgnoreCase))
            {
                why = TooRisky(real, ProfilesFolder);
                if (why != null) { Problem(top, "This folder leads to " + real + ". " + why); return; }
            }
            string other = OtherAccountFolder(real);
            if (other != null && !IsListed(OtherAccountOk, top))
            {
                Problem(top, "This is in another account's user folder (" + other + "), so it was left alone. " +
                    "To fix it anyway, add it with \"Add another folder...\" and click Yes.");
                return;
            }
            realTop = real;
            drivePermissions = Native.DriveHasPermissions(real);
            if (!drivePermissions) NoPermissionsDrive++;
            if (undo != null) undo.WriteLine("# folder: " + real);

            Stack<string> stack = new Stack<string>();
            stack.Push(top);
            while (stack.Count > 0)
            {
                if (StopAsked) return;
                string dir = stack.Pop();
                bool isTop = string.Equals(dir, top, StringComparison.Ordinal);
                Now = dir;
                string name = Path.GetFileName(dir);
                if (SkipClaude && name.IndexOf("claude", StringComparison.OrdinalIgnoreCase) >= 0)
                { LeftAlone("Has \"Claude\" in its name", dir); continue; }
                if (IsInsideListed(LeaveOut, dir)) { LeftAlone("On your leave-alone list", dir); continue; }
                foreach (string sub in ProcessFolder(dir, isTop)) stack.Push(sub);
            }
        }

        // Opens one folder, checks it, fixes it, fixes the files in it, and returns its subfolders
        // (last first, so they come off the stack in order).
        List<string> ProcessFolder(string dir, bool isTop)
        {
            List<string> subfolders = new List<string>();
            SafeFileHandle h = Native.Open(dir, ItemAccess(true), isTop);
            if (h.IsInvalid) { Problem(dir, Native.LastErrorText()); return subfolders; }
            using (h)
            {
                ItemInfo info;
                if (!IsSafeToTouch(h, dir, isTop, out info)) return subfolders;
                if ((info.Attributes & Native.FILE_ATTRIBUTE_DIRECTORY) == 0) { FilesSeen++; FixItem(h, dir, false, info); return subfolders; }
                if (!visitedFolders.Add(info.FileId)) return subfolders;   // already done as part of another chosen folder

                List<FolderEntry> children = null;
                try { children = Native.ListFolder(h); }
                catch (Exception ex) { Problem(dir, "Couldn't look inside: " + ex.Message); }
                if (SkipGit && children != null)
                {
                    foreach (FolderEntry e in children)
                        if (string.Equals(e.Name, ".git", StringComparison.OrdinalIgnoreCase)) { LeftAlone("Git project", dir); return subfolders; }
                }
                FoldersSeen++;
                FixItem(h, dir, isTop, info);
                if (children == null) return subfolders;
                if (AfterListing != null) AfterListing(dir);

                foreach (FolderEntry e in children)
                {
                    if (StopAsked) break;
                    string full = dir.EndsWith("\\") ? dir + e.Name : dir + "\\" + e.Name;
                    // A "name surrogate" reparse point is a link: a junction or a symbolic link
                    if ((e.Attributes & Native.FILE_ATTRIBUTE_REPARSE_POINT) != 0 && (e.ReparseTag & 0x20000000) != 0)
                    { LeftAlone("A link to another place (not followed)", full); continue; }
                    if ((e.Attributes & Native.FILE_ATTRIBUTE_DIRECTORY) != 0) { subfolders.Add(full); continue; }
                    FilesSeen++;
                    ProcessFile(full);
                }
            }
            subfolders.Reverse();
            return subfolders;
        }

        void ProcessFile(string path)
        {
            Now = path;
            SafeFileHandle h = Native.Open(path, ItemAccess(false), false);
            if (h.IsInvalid) { Problem(path, Native.LastErrorText()); return; }
            using (h)
            {
                ItemInfo info;
                if (!IsSafeToTouch(h, path, false, out info)) return;
                FixItem(h, path, false, info);
            }
        }

        uint ItemAccess(bool isDir)
        {
            uint a = Native.FILE_READ_ATTRIBUTES | Native.SYNCHRONIZE;
            if (isDir) a |= Native.FILE_LIST_DIRECTORY;
            if (drivePermissions) a |= Native.READ_CONTROL;
            if (Kind != JobKind.Check)
            {
                a |= Native.FILE_WRITE_ATTRIBUTES;
                if (drivePermissions) a |= Native.WRITE_DAC | Native.WRITE_OWNER;
            }
            return a;
        }

        // The checks made on the open handle, which can't be fooled by a name being swapped:
        // not a link, still inside the chosen folder, and (for a file) no other names elsewhere.
        bool IsSafeToTouch(SafeFileHandle h, string path, bool isTop, out ItemInfo info)
        {
            try { info = Native.GetInfo(h); }
            catch (Exception ex) { info = new ItemInfo(); Problem(path, ex.Message); return false; }
            if (!isTop && (info.Attributes & Native.FILE_ATTRIBUTE_REPARSE_POINT) != 0 && (info.ReparseTag & 0x20000000) != 0)
            { LeftAlone("A link to another place (not followed)", path); return false; }
            string fp;
            try { fp = Native.FinalPath(h); }
            catch (Exception ex) { Problem(path, "Couldn't tell where it really is: " + ex.Message); return false; }
            if (!IsInside(fp, realTop))
            {
                Problem(path, "It led outside the chosen folder, to " + fp + ", so it was left alone.");
                return false;
            }
            if ((info.Attributes & Native.FILE_ATTRIBUTE_DIRECTORY) == 0 && info.Links > 1)
            {
                LeftAlone("Has more than one name (a hard link), so it may belong somewhere else too", path);
                return false;
            }
            return true;
        }

        static bool IsInside(string path, string folder)
        {
            if (string.IsNullOrEmpty(folder)) return false;
            string f = folder.TrimEnd('\\');
            return string.Equals(path.TrimEnd('\\'), f, StringComparison.OrdinalIgnoreCase)
                || path.StartsWith(f + "\\", StringComparison.OrdinalIgnoreCase);
        }

        static bool IsListed(List<string> list, string path)
        {
            foreach (string raw in list)
                if (!string.IsNullOrEmpty(raw) && string.Equals(raw.TrimEnd('\\'), path.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        static bool IsInsideListed(List<string> list, string path)
        {
            foreach (string raw in list)
                if (!string.IsNullOrEmpty(raw) && IsInside(path, raw)) return true;
            return false;
        }

        // The other account's user folder that a path is in, or null (also null for this person's own)
        string OtherAccountFolder(string path)
        {
            string users = ProfilesFolder;
            if (string.IsNullOrEmpty(users)) users = DefaultProfilesFolder();
            if (string.IsNullOrEmpty(users) || !path.StartsWith(users.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase)) return null;
            string rest = path.Substring(users.TrimEnd('\\').Length + 1);
            int cut = rest.IndexOf('\\');
            string account = users.TrimEnd('\\') + "\\" + (cut < 0 ? rest : rest.Substring(0, cut));
            if (!string.IsNullOrEmpty(UserProfile) && string.Equals(account, UserProfile.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) return null;
            return account;
        }

        // Every Program Files folder Windows lists, from its own 64-bit settings: the 64-bit one
        // even if this runs as a 32-bit program (which is told only of the x86 one), and
        // "Program Files (Arm)" on Arm laptops. (Only admins can change these settings.)
        static List<string> ProgramFolders()
        {
            List<string> list = new List<string>();
            try
            {
                using (RegistryKey hklm = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                using (RegistryKey cv = hklm.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion"))
                {
                    if (cv != null)
                        foreach (string name in new string[] { "ProgramFilesDir", "ProgramFilesDir (x86)", "ProgramFilesDir (Arm)", "ProgramW6432Dir" })
                        {
                            string v = cv.GetValue(name) as string;
                            if (!string.IsNullOrEmpty(v)) list.Add(Environment.ExpandEnvironmentVariables(v).TrimEnd('\\'));
                        }
                }
            }
            catch (Exception) { }   // the usual folders above are refused all the same
            return list;
        }

        static string DefaultProfilesFolder()
        {
            string me = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            return string.IsNullOrEmpty(me) ? null : Path.GetDirectoryName(me.TrimEnd('\\'));
        }

        // Folders that must never be handed to one person. Returns why, or null when it's fine.
        // profilesFolder: where accounts' user folders are (C:\Users); null uses this PC's.
        public static string TooRisky(string path, string profilesFolder)
        {
            string p;
            // Windows' long form (\\?\C:\... or \\?\UNC\server\...) is read as the plain path it names
            if (path != null && path.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase)) path = @"\\" + path.Substring(8);
            else if (path != null && path.StartsWith(@"\\?\")) path = path.Substring(4);
            try { p = Path.GetFullPath(path).TrimEnd('\\'); }
            catch { return "That isn't a folder name Windows understands."; }
            string root = Path.GetPathRoot(p + "\\");
            // Another computer's folders follow that computer's own rules, which a fix from here
            // could upset (and the admin rights used here don't reach there)
            const string network = "Folders on another computer or on a network drive can't be fixed from here. Fix them on the computer that has them.";
            if (p.StartsWith(@"\\")) return network;
            try { if (root != null && new DriveInfo(root).DriveType == DriveType.Network) return network; }
            catch (ArgumentException) { }
            if (p.Length <= 2 || (root != null && root.TrimEnd('\\').Equals(p, StringComparison.OrdinalIgnoreCase)))
                return "A whole drive is too much: Windows and programs keep their own files there. Pick folders on it instead.";
            string[] system = {
                Environment.GetFolderPath(Environment.SpecialFolder.Windows),
                Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),
                Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            };
            List<string> refused = new List<string>(system);
            refused.AddRange(ProgramFolders());
            foreach (string s in refused)
            {
                if (string.IsNullOrEmpty(s)) continue;
                if (IsInside(p, s)) return "Windows and installed programs need this folder to stay as it is.";
            }
            // Windows' own folders at the top of any drive: the Recycle Bin (it holds every
            // account's deleted files), restore points, recovery and setup leftovers
            string first = p.Substring(root.TrimEnd('\\').Length).TrimStart('\\');
            int slash = first.IndexOf('\\');
            if (slash >= 0) first = first.Substring(0, slash);
            if (first.StartsWith("$")) return "Windows keeps its own files in folders whose names start with $ (such as the Recycle Bin).";
            foreach (string s in new string[] { "System Volume Information", "Recovery", "Config.Msi", "Boot", "EFI", "PerfLogs" })
                if (first.Equals(s, StringComparison.OrdinalIgnoreCase)) return "Windows needs this folder to stay as it is.";
            string users = string.IsNullOrEmpty(profilesFolder) ? DefaultProfilesFolder() : profilesFolder.TrimEnd('\\');
            if (!string.IsNullOrEmpty(users))
            {
                if (p.Equals(users, StringComparison.OrdinalIgnoreCase))
                    return "This holds everyone's files on this PC. Pick folders inside one person's folder instead.";
                if (p.StartsWith(users + "\\", StringComparison.OrdinalIgnoreCase))
                {
                    string[] parts = p.Substring(users.Length + 1).Split('\\');
                    if (parts[0].Equals("Default", StringComparison.OrdinalIgnoreCase))
                        return "Windows copies this folder for every new account, so changing it would change accounts made later.";
                    if (parts.Length == 1)
                        return "A whole user folder includes AppData, where Windows and apps keep settings. Pick folders inside it, such as Desktop or Documents.";
                    if (parts[1].Equals("AppData", StringComparison.OrdinalIgnoreCase))
                        return "AppData is where Windows and apps keep their settings; changing its owners can break them.";
                }
            }
            return null;
        }

        // ---------------------------------------------------------------- one folder or file

        static readonly SecurityIdentifier[] Blockers = {
            new SecurityIdentifier("S-1-1-0"),        // Everyone
            new SecurityIdentifier("S-1-2-0"),        // Local
            new SecurityIdentifier("S-1-5-4"),        // Interactive
            new SecurityIdentifier("S-1-5-11"),       // Authenticated Users
            new SecurityIdentifier("S-1-5-32-544"),   // Administrators
            new SecurityIdentifier("S-1-5-32-545"),   // Users
            new SecurityIdentifier("S-1-5-113"),      // Local account
            new SecurityIdentifier("S-1-5-114"),      // Local account and member of Administrators
        };
        const int FullControl = 0x1F01FF;

        bool IsBlocker(SecurityIdentifier sid)
        {
            if (sid.Equals(user)) return true;
            foreach (SecurityIdentifier b in Blockers) if (sid.Equals(b)) return true;
            return false;
        }

        static bool IsFull(int mask) { return (mask & FullControl) == FullControl || (mask & 0x10000000) != 0; }

        // Fixes one open folder or file. info holds its attributes as they are now (read from the handle).
        void FixItem(SafeFileHandle h, string path, bool isTop, ItemInfo info)
        {
            Now = path;
            bool isDir = (info.Attributes & Native.FILE_ATTRIBUTE_DIRECTORY) != 0;
            bool checkOnly = Kind == JobKind.Check;
            bool doOwner = MakeOwner && drivePermissions;
            bool doAccess = AllowEdit && drivePermissions;
            bool needRO = ClearReadOnly && !isDir && (info.Attributes & Native.FILE_ATTRIBUTE_READONLY) != 0;
            if (!doOwner && !doAccess && !needRO) { AlreadyFine++; return; }

            RawSecurityDescriptor sd = null;
            if (drivePermissions)
            {
                try { sd = new RawSecurityDescriptor(Native.ReadSecurity(h), 0); }
                catch (Exception ex) { Problem(path, "Couldn't read who owns it: " + ex.Message); return; }
            }

            bool needOwner = doOwner && (sd.Owner == null || !sd.Owner.Equals(user));
            RawAcl dacl = sd == null ? null : sd.DiscretionaryAcl;   // null: everyone may already do everything
            RawAcl newDacl = null;
            int removed = 0;
            if (doAccess && dacl != null)
            {
                bool hasFull = false;
                RawAcl kept = new RawAcl(dacl.Revision, dacl.Count + 1);
                int firstInherited = -1;
                for (int i = 0; i < dacl.Count; i++)
                {
                    QualifiedAce qa = dacl[i] as QualifiedAce;
                    if (qa != null && qa.AceQualifier == AceQualifier.AccessDenied && IsBlocker(qa.SecurityIdentifier))
                    { removed++; continue; }
                    if (qa != null && qa.AceQualifier == AceQualifier.AccessAllowed && qa.SecurityIdentifier.Equals(user)
                        && (qa.AceFlags & AceFlags.InheritOnly) == 0 && IsFull(qa.AccessMask))
                    {
                        // A folder's entry must also pass on to new files and folders made in it
                        AceFlags both = AceFlags.ObjectInherit | AceFlags.ContainerInherit;
                        if (!isDir || (qa.AceFlags & both) == both) hasFull = true;
                    }
                    if (firstInherited < 0 && (dacl[i].AceFlags & AceFlags.Inherited) != 0) firstInherited = kept.Count;
                    kept.InsertAce(kept.Count, dacl[i].Copy());
                }
                if (!hasFull)
                {
                    // Explicit entries go before inherited ones, as Windows expects
                    AceFlags flags = isDir ? (AceFlags.ObjectInherit | AceFlags.ContainerInherit) : AceFlags.None;
                    CommonAce mine = new CommonAce(flags, AceQualifier.AccessAllowed, FullControl, user, false, null);
                    kept.InsertAce(firstInherited < 0 ? kept.Count : firstInherited, mine);
                }
                if (!hasFull || removed > 0) newDacl = kept;
            }

            if (!needOwner && newDacl == null && !needRO) { AlreadyFine++; return; }

            if (!checkOnly)
            {
                // The old settings go in the undo list before anything changes
                string old = sd == null ? "-" : sd.GetSddlForm(AccessControlSections.Owner | AccessControlSections.Access);
                undo.WriteLine(old + "\t" + (needRO ? "1" : "0") + "\t" + (isTop ? "T" : isDir ? "D" : "F") + "\t" + info.FileId + "\t" + path);
                try
                {
                    if (needOwner || newDacl != null)
                    {
                        RawSecurityDescriptor nsd = new RawSecurityDescriptor(sd.ControlFlags,
                            needOwner ? user : sd.Owner, null, null, newDacl ?? dacl);
                        uint what = (needOwner ? Native.OWNER_INFO : 0u) | (newDacl != null ? Native.DACL_INFO : 0u);
                        Native.WriteSecurity(h, what, nsd);
                    }
                    if (needRO) Native.SetAttributes(h, info.Attributes & ~Native.FILE_ATTRIBUTE_READONLY);
                }
                catch (Exception ex) { Problem(path, ex.Message); return; }
            }
            ChangedCount++;
            if (needOwner) OwnerCount++;
            if (newDacl != null) AccessCount++;
            DeniesRemoved += removed;
            if (needRO) ReadOnlyCount++;
        }

        // ---------------------------------------------------------------- putting it back

        void RunUndo()
        {
            List<string> lines = new List<string>();
            string person = null;
            using (StreamReader r = new StreamReader(UndoFile, Encoding.UTF8))
            {
                string line;
                while ((line = r.ReadLine()) != null)
                {
                    if (line.StartsWith("# person: ")) person = line.Substring(10).Trim();
                    else if (line.Length > 0 && line[0] != '#') lines.Add(line);
                }
            }
            if (person == null || !string.Equals(person, UserSid, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("This undo list belongs to another account, so nothing was changed.");

            for (int i = lines.Count - 1; i >= 0; i--)
            {
                if (StopAsked) break;
                string[] f = lines[i].Split(new char[] { '\t' }, 5);
                if (f.Length < 5) { Problem(lines[i], "This line of the undo list is damaged."); continue; }
                string path = f[4];
                Now = path;
                bool hasSecurity = f[0] != "-";
                uint access = Native.FILE_READ_ATTRIBUTES | Native.FILE_WRITE_ATTRIBUTES | Native.SYNCHRONIZE
                    | (hasSecurity ? Native.READ_CONTROL | Native.WRITE_DAC | Native.WRITE_OWNER : 0u);
                SafeFileHandle h = Native.Open(path, access, f[2] == "T");
                if (h.IsInvalid)
                {
                    int err = Marshal.GetLastWin32Error();
                    Problem(path, err == 2 || err == 3 ? "It isn't there any more." : Native.ErrorText(err));
                    continue;
                }
                using (h)
                {
                    try
                    {
                        // Only the very same file or folder the fix changed (a new one with the same name is left alone)
                        ItemInfo info = Native.GetInfo(h);
                        if (!string.Equals(info.FileId, f[3], StringComparison.OrdinalIgnoreCase))
                        { Problem(path, "It was replaced after the fix, so it was left as it is."); continue; }
                        // And never anything in Windows' or programs' folders, whatever the list says
                        string risky = TooRisky(Native.FinalPath(h), ProfilesFolder);
                        if (risky != null) { Problem(path, risky); continue; }
                        if (hasSecurity) Native.WriteSecurity(h, Native.OWNER_INFO | Native.DACL_INFO, new RawSecurityDescriptor(f[0]));
                        if (f[1] == "1") Native.SetAttributes(h, Native.GetInfo(h).Attributes | Native.FILE_ATTRIBUTE_READONLY);
                        PutBack++;
                    }
                    catch (Exception ex) { Problem(path, ex.Message); }
                }
            }
            if (!StopAsked)
            {
                // Marked as done by its name. A virus scanner may hold the file a moment, so try a
                // few times; if it still can't be renamed, everything was put back all the same.
                string done = Path.Combine(Path.GetDirectoryName(UndoFile),
                    Path.GetFileNameWithoutExtension(UndoFile) + " - put back.txt");
                Exception last = null;
                for (int i = 0; i < 5; i++)
                {
                    try
                    {
                        if (File.Exists(done)) File.Delete(done);
                        File.Move(UndoFile, done);
                        UndoFile = done;
                        last = null;
                        break;
                    }
                    catch (IOException ex) { last = ex; }
                    catch (UnauthorizedAccessException ex) { last = ex; }
                    Thread.Sleep(200);
                }
                if (last != null)
                    Problem(UndoFile, "Everything was put back, but this undo list couldn't be marked as done (" + last.Message +
                        "). \"Undo the last fix\" may offer it again; doing it again changes nothing.");
            }
        }

        // ---------------------------------------------------------------- lists for the report

        // Each path once: a chosen folder inside another one can meet the same left-alone folder twice
        readonly HashSet<string> leftAlonePaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        void LeftAlone(string why, string path)
        {
            if (!leftAlonePaths.Add(path)) return;
            LeftAloneCount++;
            lock (listLock) if (leftAlone.Count < ListCap) leftAlone.Add(why + ":  " + path);
        }

        void Problem(string path, string why)
        {
            ProblemCount++;
            lock (listLock) if (problems.Count < ListCap) problems.Add(path + "  -  " + why);
        }

        // Counts the changed items in an undo list (for "Undo the last fix")
        public static int CountUndoLines(string file)
        {
            int n = 0;
            using (StreamReader r = new StreamReader(file, Encoding.UTF8))
            {
                string line;
                while ((line = r.ReadLine()) != null) if (line.Length > 0 && line[0] != '#') n++;
            }
            return n;
        }

        // ---------------------------------------------------------------- helpers the checks use
        // Each switches the admin rights on only for its own call, like a job does.

        public static string GetSddl(string path)
        {
            Native.BeginAdminRights();
            try
            {
                using (SafeFileHandle h = Native.Open(path, Native.READ_CONTROL, false))
                {
                    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                    return new RawSecurityDescriptor(Native.ReadSecurity(h), 0)
                        .GetSddlForm(AccessControlSections.Owner | AccessControlSections.Access);
                }
            }
            finally { Native.EndAdminRights(); }
        }

        public static uint GetAttributes(string path)
        {
            Native.BeginAdminRights();
            try
            {
                using (SafeFileHandle h = Native.Open(path, Native.FILE_READ_ATTRIBUTES, false))
                {
                    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                    return Native.GetInfo(h).Attributes;
                }
            }
            finally { Native.EndAdminRights(); }
        }

        public static string GetFileId(string path)
        {
            Native.BeginAdminRights();
            try
            {
                using (SafeFileHandle h = Native.Open(path, Native.FILE_READ_ATTRIBUTES, false))
                {
                    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                    return Native.GetInfo(h).FileId;
                }
            }
            finally { Native.EndAdminRights(); }
        }

        public static void SetSddl(string path, string sddl)
        {
            Native.BeginAdminRights();
            try
            {
                using (SafeFileHandle h = Native.Open(path, Native.READ_CONTROL | Native.WRITE_DAC | Native.WRITE_OWNER, false))
                {
                    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                    Native.WriteSecurity(h, Native.OWNER_INFO | Native.DACL_INFO, new RawSecurityDescriptor(sddl));
                }
            }
            finally { Native.EndAdminRights(); }
        }

        public static List<FolderEntry> List(string path)
        {
            Native.BeginAdminRights();
            try
            {
                using (SafeFileHandle h = Native.Open(path, Native.FILE_LIST_DIRECTORY | Native.SYNCHRONIZE, false))
                {
                    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                    return Native.ListFolder(h);
                }
            }
            finally { Native.EndAdminRights(); }
        }
    }

    // ---------------------------------------------------------------- Windows calls

    static class Native
    {
        public const uint READ_CONTROL = 0x00020000, WRITE_DAC = 0x00040000, WRITE_OWNER = 0x00080000;
        public const uint FILE_READ_ATTRIBUTES = 0x80, FILE_WRITE_ATTRIBUTES = 0x100, FILE_LIST_DIRECTORY = 0x1, SYNCHRONIZE = 0x00100000;
        public const uint FILE_ATTRIBUTE_READONLY = 0x1, FILE_ATTRIBUTE_DIRECTORY = 0x10, FILE_ATTRIBUTE_NORMAL = 0x80, FILE_ATTRIBUTE_REPARSE_POINT = 0x400;
        public const uint OWNER_INFO = 0x1, DACL_INFO = 0x4;
        const uint FILE_SHARE_ALL = 0x7, OPEN_EXISTING = 3, FILE_PERSISTENT_ACLS = 0x8;
        const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000, FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;
        const int FileBasicInfo = 0, FileAttributeTagInfo = 9, FileFullDirectoryInfo = 14;
        const int ERROR_NO_MORE_FILES = 18, ERROR_INSUFFICIENT_BUFFER = 122, ERROR_NOT_ALL_ASSIGNED = 1300;

        [StructLayout(LayoutKind.Sequential)]
        struct FILE_BASIC_INFO { public long CreationTime, LastAccessTime, LastWriteTime, ChangeTime; public uint FileAttributes; }

        [StructLayout(LayoutKind.Sequential)]
        struct FILE_ATTRIBUTE_TAG_INFO { public uint FileAttributes; public uint ReparseTag; }

        // FILETIMEs are written as pairs of 32-bit numbers so the layout matches Windows' exactly
        [StructLayout(LayoutKind.Sequential)]
        struct BY_HANDLE_FILE_INFORMATION
        {
            public uint FileAttributes;
            public uint CreationLow, CreationHigh, AccessLow, AccessHigh, WriteLow, WriteHigh;
            public uint VolumeSerialNumber, FileSizeHigh, FileSizeLow, NumberOfLinks, FileIndexHigh, FileIndexLow;
        }

        [StructLayout(LayoutKind.Sequential, Pack = 4)]
        struct TOKEN_PRIVILEGES { public uint Count; public long Luid; public uint Attributes; }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandleEx(SafeFileHandle h, int infoClass, IntPtr buffer, uint size);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandleEx(SafeFileHandle h, int infoClass, out FILE_ATTRIBUTE_TAG_INFO info, uint size);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandle(SafeFileHandle h, out BY_HANDLE_FILE_INFORMATION info);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetFileInformationByHandle(SafeFileHandle h, int infoClass, ref FILE_BASIC_INFO info, uint size);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetFinalPathNameByHandleW(SafeFileHandle h, StringBuilder path, uint length, uint flags);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool GetVolumePathNameW(string name, StringBuilder volume, uint length);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool GetVolumeInformationW(string root, StringBuilder name, uint nameLength, IntPtr serial,
            IntPtr maxComponent, out uint flags, StringBuilder fsName, uint fsNameLength);
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool GetKernelObjectSecurity(SafeFileHandle h, uint info, byte[] sd, uint length, out uint needed);
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool SetKernelObjectSecurity(SafeFileHandle h, uint info, byte[] sd);
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool ImpersonateSelf(int level);
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool RevertToSelf();
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool OpenThreadToken(IntPtr thread, uint access, bool openAsSelf, out IntPtr token);
        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool LookupPrivilegeValueW(string system, string name, out long luid);
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool AdjustTokenPrivileges(IntPtr token, bool disableAll, ref TOKEN_PRIVILEGES state, uint length, IntPtr previous, IntPtr returned);
        [DllImport("kernel32.dll")]
        static extern IntPtr GetCurrentThread();
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr h);

        // Paths of any length: \\?\C:\... and \\?\UNC\server\share\...
        static string Long(string path)
        {
            if (path.StartsWith(@"\\?\")) return path;
            if (path.StartsWith(@"\\")) return @"\\?\UNC\" + path.Substring(2);
            return @"\\?\" + path;
        }

        public static string ErrorText(int code) { return new Win32Exception(code).Message; }
        public static string LastErrorText() { return ErrorText(Marshal.GetLastWin32Error()); }

        // NTFS drives keep owners and permissions; most USB sticks and memory cards (FAT, exFAT) don't
        public static bool DriveHasPermissions(string path)
        {
            StringBuilder volume = new StringBuilder(1024);
            if (!GetVolumePathNameW(path.EndsWith("\\") ? path : path + "\\", volume, (uint)volume.Capacity)) return true;
            uint flags;
            if (!GetVolumeInformationW(volume.ToString(), null, 0, IntPtr.Zero, IntPtr.Zero, out flags, null, 0)) return true;
            return (flags & FILE_PERSISTENT_ACLS) != 0;
        }

        // Switches on the backup, restore and take-ownership rights that admins have but that start
        // switched off - for the calling thread only (it works as a copy of itself), so the window
        // and everything else in the program never has them. EndAdminRights switches them off.
        public static void BeginAdminRights()
        {
            if (!ImpersonateSelf(2)) throw new Win32Exception(Marshal.GetLastWin32Error());
            IntPtr token = IntPtr.Zero;
            try
            {
                if (!OpenThreadToken(GetCurrentThread(), 0x28, true, out token)) throw new Win32Exception(Marshal.GetLastWin32Error());
                foreach (string name in new string[] { "SeBackupPrivilege", "SeRestorePrivilege", "SeTakeOwnershipPrivilege" })
                {
                    TOKEN_PRIVILEGES tp = new TOKEN_PRIVILEGES();
                    tp.Count = 1;
                    tp.Attributes = 2;   // enabled
                    if (!LookupPrivilegeValueW(null, name, out tp.Luid)) throw new Win32Exception(Marshal.GetLastWin32Error());
                    bool ok = AdjustTokenPrivileges(token, false, ref tp, 0, IntPtr.Zero, IntPtr.Zero);
                    int err = Marshal.GetLastWin32Error();
                    if (!ok || err == ERROR_NOT_ALL_ASSIGNED)
                        throw new InvalidOperationException("This needs admin rights. Start Regain File-Folder Ownership again and click Yes when Windows asks.");
                }
            }
            catch { RevertToSelf(); throw; }
            finally { if (token != IntPtr.Zero) CloseHandle(token); }
        }

        public static void EndAdminRights() { RevertToSelf(); }

        // Opens a folder or file for reading or changing its settings, whatever its permissions say.
        // followLink: open what a link points to (only for the chosen folders themselves).
        public static SafeFileHandle Open(string path, uint access, bool followLink)
        {
            uint flags = FILE_FLAG_BACKUP_SEMANTICS | (followLink ? 0u : FILE_FLAG_OPEN_REPARSE_POINT);
            return CreateFileW(Long(path), access, FILE_SHARE_ALL, IntPtr.Zero, OPEN_EXISTING, flags, IntPtr.Zero);
        }

        public static ItemInfo GetInfo(SafeFileHandle h)
        {
            BY_HANDLE_FILE_INFORMATION b;
            if (!GetFileInformationByHandle(h, out b)) throw new Win32Exception(Marshal.GetLastWin32Error());
            ItemInfo i = new ItemInfo();
            i.Attributes = b.FileAttributes;
            i.Links = b.NumberOfLinks;
            i.FileId = b.VolumeSerialNumber.ToString("X8") + ":" + b.FileIndexHigh.ToString("X8") + b.FileIndexLow.ToString("X8");
            if ((b.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0)
            {
                FILE_ATTRIBUTE_TAG_INFO t;
                if (!GetFileInformationByHandleEx(h, FileAttributeTagInfo, out t, (uint)Marshal.SizeOf(typeof(FILE_ATTRIBUTE_TAG_INFO))))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                i.ReparseTag = t.ReparseTag;
            }
            return i;
        }

        // Where an open folder or file really is, as C:\... or \\server\share\...
        public static string FinalPath(SafeFileHandle h)
        {
            StringBuilder sb = new StringBuilder(1024);
            uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
            if (n == 0) throw new Win32Exception(Marshal.GetLastWin32Error());
            if (n >= sb.Capacity)
            {
                sb = new StringBuilder((int)n + 1);
                n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
                if (n == 0 || n >= sb.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            string s = sb.ToString();
            if (s.StartsWith(@"\\?\UNC\")) return @"\\" + s.Substring(8);
            if (s.StartsWith(@"\\?\")) return s.Substring(4);
            return s;
        }

        public static byte[] ReadSecurity(SafeFileHandle h)
        {
            uint needed;
            byte[] buf = new byte[1024];
            if (GetKernelObjectSecurity(h, OWNER_INFO | DACL_INFO, buf, (uint)buf.Length, out needed)) return buf;
            int err = Marshal.GetLastWin32Error();
            if (err != ERROR_INSUFFICIENT_BUFFER) throw new Win32Exception(err);
            buf = new byte[needed];
            if (!GetKernelObjectSecurity(h, OWNER_INFO | DACL_INFO, buf, needed, out needed)) throw new Win32Exception(Marshal.GetLastWin32Error());
            return buf;
        }

        // Windows drops a DACL's "auto-inherited" mark (the AI in D:AI or D:PAI) when the DACL
        // is written, unless "auto-inherit required" is asked for too. Asking for it keeps the
        // mark (found 2026-11-28 by writing a test file both ways); without it both Fix and Undo
        // would quietly change how Windows' Security tab treats the file.
        public static void WriteSecurity(SafeFileHandle h, uint info, RawSecurityDescriptor sd)
        {
            if ((info & DACL_INFO) != 0 && (sd.ControlFlags & ControlFlags.DiscretionaryAclAutoInherited) != 0)
                sd.SetFlags(sd.ControlFlags | ControlFlags.DiscretionaryAclAutoInheritRequired);
            byte[] bytes = new byte[sd.BinaryLength];
            sd.GetBinaryForm(bytes, 0);
            if (!SetKernelObjectSecurity(h, info, bytes)) throw new Win32Exception(Marshal.GetLastWin32Error());
        }

        // Changes only the attributes; zero times mean "leave the dates as they are"
        public static void SetAttributes(SafeFileHandle h, uint attrs)
        {
            FILE_BASIC_INFO b = new FILE_BASIC_INFO();
            b.FileAttributes = attrs == 0 ? FILE_ATTRIBUTE_NORMAL : attrs;
            if (!SetFileInformationByHandle(h, FileBasicInfo, ref b, (uint)Marshal.SizeOf(typeof(FILE_BASIC_INFO))))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        }

        // Lists an open folder (opened through the backup right, so even a locked folder can be
        // looked into). For a link, its kind (the "reparse tag") comes back in the EaSize field.
        public static List<FolderEntry> ListFolder(SafeFileHandle h)
        {
            List<FolderEntry> list = new List<FolderEntry>();
            const int size = 64 * 1024;
            IntPtr buf = Marshal.AllocHGlobal(size);
            try
            {
                while (GetFileInformationByHandleEx(h, FileFullDirectoryInfo, buf, size))
                {
                    int off = 0;
                    while (true)
                    {
                        int next = Marshal.ReadInt32(buf, off);
                        FolderEntry e = new FolderEntry();
                        e.Attributes = (uint)Marshal.ReadInt32(buf, off + 56);
                        int nameBytes = Marshal.ReadInt32(buf, off + 60);
                        e.ReparseTag = (uint)Marshal.ReadInt32(buf, off + 64);
                        e.Name = Marshal.PtrToStringUni(IntPtr.Add(buf, off + 68), nameBytes / 2);
                        if (e.Name != "." && e.Name != "..") list.Add(e);
                        if (next == 0) break;
                        off += next;
                    }
                }
                int err = Marshal.GetLastWin32Error();
                if (err != ERROR_NO_MORE_FILES) throw new Win32Exception(err);
            }
            finally { Marshal.FreeHGlobal(buf); }
            return list;
        }
    }
}
