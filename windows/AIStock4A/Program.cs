using System.IO.Pipes;
using System.Text;

namespace AIStock4A;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        using var mutex = new Mutex(initiallyOwned: true, AppConstants.SingleInstanceMutex, out bool createdNew);
        if (!createdNew)
        {
            SignalExistingInstance();
            return;
        }

        ApplicationConfiguration.Initialize();
        Application.Run(new TrayApplicationContext());
    }

    private static void SignalExistingInstance()
    {
        try
        {
            using var client = new NamedPipeClientStream(".", AppConstants.SingleInstancePipe, PipeDirection.Out);
            client.Connect(timeout: 600);
            var bytes = Encoding.UTF8.GetBytes("SHOW\n");
            client.Write(bytes, 0, bytes.Length);
            client.Flush();
        }
        catch
        {
            // Ignore if the existing instance is shutting down or busy.
        }
    }
}
