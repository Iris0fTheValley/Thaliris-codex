using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

namespace Thaliris
{
    public sealed class DesktopRestart
    {
        // RM_UNIQUE_PROCESS contains a DWORD followed by two DWORDs (FILETIME).
        [StructLayout(LayoutKind.Sequential)]
        struct Identity { public int Pid; public uint Low, High; }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct ProcessInfo
        {
            public Identity Process;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string Name;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] public string Service;
            public uint Type, Status, Session, Restartable;
        }

        [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        static extern int RmStartSession(out uint session, uint flags, StringBuilder key);
        [DllImport("rstrtmgr.dll")]
        static extern int RmRegisterResources(uint session, uint files, IntPtr paths,
            uint count, Identity[] processes, uint services, IntPtr names);
        [DllImport("rstrtmgr.dll")]
        static extern int RmGetList(uint session, out uint needed, ref uint count,
            [Out] ProcessInfo[] affected, out uint rebootReasons);
        [DllImport("rstrtmgr.dll")]
        static extern int RmShutdown(uint session, uint flags, IntPtr callback);
        [DllImport("rstrtmgr.dll")]
        static extern int RmEndSession(uint session);

        static void Check(int error)
        {
            if (error != 0) throw new Win32Exception(error);
        }

        public int RequestExit(int pid, long start, int windowsSession)
        {
            var target = new Identity { Pid = pid, Low = (uint)start, High = (uint)(start >> 32) };
            Check(RmStartSession(out uint session, 0, new StringBuilder(33)));
            try
            {
                Check(RmRegisterResources(session, 0, IntPtr.Zero, 1, new[] { target }, 0, IntPtr.Zero));
                // A larger affected set returns ERROR_MORE_DATA. Never expand the scope.
                uint count = 1;
                var affected = new ProcessInfo[1];
                Check(RmGetList(session, out _, ref count, affected, out uint reasons));
                if (count != 1 || reasons != 0 || affected[0].Session != windowsSession ||
                    !affected[0].Process.Equals(target) || !string.IsNullOrEmpty(affected[0].Service))
                    throw new InvalidOperationException("Unexpected Restart Manager target");
                return RmShutdown(session, 0, IntPtr.Zero); // Never force a shutdown.
            }
            finally { RmEndSession(session); }
        }

        [ComImport, Guid("2E941141-7F97-4756-BA1D-9DECDE894A3D"),
         InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IApplicationActivationManager
        {
            void ActivateApplication([MarshalAs(UnmanagedType.LPWStr)] string appId,
                [MarshalAs(UnmanagedType.LPWStr)] string arguments, uint options, out uint pid);
        }

        static readonly Guid ActivationClass = new Guid("45BA127D-10A8-46EA-8AB7-56EA9078943C");

        // Resolve the official activation interface before requesting a shutdown.
        readonly IApplicationActivationManager manager =
            (IApplicationActivationManager)Activator.CreateInstance(Type.GetTypeFromCLSID(ActivationClass));

        public uint OpenDesktop()
        {
            manager.ActivateApplication("OpenAI.Codex_2p2nqsd0c76g0!App", null, 0, out uint pid);
            return pid;
        }
    }
}
