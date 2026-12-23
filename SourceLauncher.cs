using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("手办照片库 · 源码启动器")]
[assembly: AssemblyProduct("FigureWorkbench")]
[assembly: AssemblyVersion("0.4.0.0")]
[assembly: AssemblyFileVersion("0.4.0.0")]
[assembly: AssemblyInformationalVersion("0.4.0")]

internal static class SourceLauncher
{
    private static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;

    private static string FindUv()
    {
        foreach (string entry in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            string dir = entry.Trim().Trim('"');
            if (!Path.IsPathRooted(dir)) continue;
            string uv = Path.Combine(dir, "uv.exe");
            if (File.Exists(uv)) return uv;
        }
        throw new FileNotFoundException("源码版首次启动需要 Python 3.12 和 uv。也可直接使用 Windows 免安装版。");
    }

    private static int Run(string file, string args)
    {
        var start = new ProcessStartInfo(file, args) {
            WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardError = true
        };
        using (var process = Process.Start(start))
        {
            string errors = process.StandardError.ReadToEnd();
            process.WaitForExit();
            if (process.ExitCode != 0 && errors.Length > 0)
                throw new InvalidOperationException(errors.Substring(Math.Max(0, errors.Length - 1200)));
            return process.ExitCode;
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool test = args.Length == 2 && args[0] == "--self-test";
        try
        {
            if (!File.Exists(Path.Combine(Root, "photo_workbench", "__main__.py")) ||
                !File.Exists(Path.Combine(Root, "uv.lock")))
                throw new FileNotFoundException("请完整解压源码包，并保留启动器旁的源码文件。");
            string python = Path.Combine(Root, ".venv", "Scripts", "python.exe");
            if (!File.Exists(python) ||
                !File.Exists(Path.Combine(Root, ".venv", "Lib", "site-packages", "psd_tools", "__init__.py")))
            {
                if (Run(FindUv(), "sync --locked --no-dev --python 3.12 --no-python-downloads") != 0)
                    throw new InvalidOperationException("无法准备 Python 环境，请参阅 README.md。");
            }
            // Forward the original Windows argument string, including quoted paths, without a shell.
            string command = Environment.CommandLine;
            int end = command.StartsWith("\"") ? command.IndexOf('"', 1) + 1 : command.IndexOf(' ');
            string extra = args.Length == 0 || end <= 0 ? "" : command.Substring(end);
            int code = Run(python, "-m photo_workbench " + extra);
            if (code != 0 && !test) throw new InvalidOperationException("程序退出，错误码 " + code);
            return code;
        }
        catch (Exception error)
        {
            if (!test) MessageBox.Show(error.Message, "手办照片库启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
