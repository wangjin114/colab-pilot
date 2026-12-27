using System;
using System.Threading.Tasks;

sealed partial class Pilot
{
    protected override bool ShowWithoutActivation { get { return true; } }

    async Task VerifyWindow()
    {
        for (int i = 0; i < 100 && !IsDisposed; ++i)
        {
            await Task.Delay(250);
            if (IsDisposed) return;
            var result = await web.CoreWebView2.ExecuteScriptAsync(
                "Boolean(location.hostname==='127.0.0.1' && !location.search && " +
                "document.querySelector('.instrument-grid') && document.querySelector('.brand-logo-svg #cp-core') && " +
                "document.querySelectorAll('.tab-btn').length===4 && " +
                "document.querySelector('[data-tab=fleet]').click()===undefined && document.querySelector('.fleet') && " +
                "document.querySelector('[data-tab=console]').click()===undefined && " +
                "document.querySelector('.console-config') && document.querySelector('[data-action=con-run]') && " +
                "document.querySelector('[data-action=open-settings]').click()===undefined && " +
                "document.querySelectorAll('[data-action=copy-client-setup]').length===2)");
            if (result != "true") continue;
            Environment.ExitCode = 0;
            Close();
            return;
        }
        if (!IsDisposed) Close();
    }
}
