using System;
using System.Runtime.InteropServices;

// WinForms on .NET Framework can pick only one folder. Use the native shell
// dialog so that Ctrl and Shift work the same way as in the file picker.
internal static class FolderPicker
{
    const uint PickFolders = 0x20, ForceFileSystem = 0x40, AllowMultiSelect = 0x200;
    const uint PathMustExist = 0x800, NoChangeDir = 0x8, DontAddToRecent = 0x2000000;
    const uint FileSystemPath = 0x80058000;
    const int Cancelled = unchecked((int)0x800704C7);

    public static string[] Select(IntPtr owner, string initialFolder)
    {
        var shell = Type.GetTypeFromCLSID(new Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"));
        var dialog = (IFileOpenDialog)Activator.CreateInstance(shell);
        IShellItemArray items = null;
        try
        {
            uint flags;
            dialog.GetOptions(out flags);
            dialog.SetOptions(flags | PickFolders | AllowMultiSelect | ForceFileSystem |
                              PathMustExist | NoChangeDir | DontAddToRecent);
            dialog.SetTitle("选择必读文件夹（按 Ctrl 或 Shift 可多选）");
            if (!String.IsNullOrEmpty(initialFolder))
            {
                IShellItem folder;
                var iid = typeof(IShellItem).GUID;
                if (SHCreateItemFromParsingName(initialFolder, IntPtr.Zero, ref iid, out folder) == 0)
                {
                    try { dialog.SetFolder(folder); }
                    finally { Marshal.ReleaseComObject(folder); }
                }
            }
            int result = dialog.Show(owner);
            if (result == Cancelled) return new string[0];
            Marshal.ThrowExceptionForHR(result);
            dialog.GetResults(out items);
            uint count;
            items.GetCount(out count);
            var paths = new string[count];
            for (uint i = 0; i < count; i++)
            {
                IShellItem item;
                items.GetItemAt(i, out item);
                try { item.GetDisplayName(FileSystemPath, out paths[i]); }
                finally { Marshal.ReleaseComObject(item); }
            }
            return paths;
        }
        finally
        {
            if (items != null) Marshal.ReleaseComObject(items);
            Marshal.ReleaseComObject(dialog);
        }
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int SHCreateItemFromParsingName(string path, IntPtr context, ref Guid iid, out IShellItem item);

    // The uncalled methods preserve the vtable order from ShObjIdl_core.h.
    [ComImport, Guid("D57C7288-D4AD-4768-BE02-9D969532D960"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileOpenDialog
    {
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes();
        void SetFileTypeIndex();
        void GetFileTypeIndex();
        void Advise();
        void Unadvise();
        void SetOptions(uint flags);
        void GetOptions(out uint flags);
        void SetDefaultFolder();
        void SetFolder(IShellItem folder);
        void GetFolder();
        void GetCurrentSelection();
        void SetFileName();
        void GetFileName();
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel();
        void SetFileNameLabel();
        void GetResult();
        void AddPlace();
        void SetDefaultExtension();
        void Close();
        void SetClientGuid();
        void ClearClientData();
        void SetFilter();
        void GetResults(out IShellItemArray items);
    }

    [ComImport, Guid("B63EA76D-1F85-456F-A19C-48159EFA858B"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItemArray
    {
        void BindToHandler();
        void GetPropertyStore();
        void GetPropertyDescriptionList();
        void GetAttributes();
        void GetCount(out uint count);
        void GetItemAt(uint index, out IShellItem item);
    }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem
    {
        void BindToHandler();
        void GetParent();
        void GetDisplayName(uint type, [MarshalAs(UnmanagedType.LPWStr)] out string path);
    }
}
