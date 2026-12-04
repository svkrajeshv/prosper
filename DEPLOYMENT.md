# Deploy Prosper from VS Code

These steps follow the Azure portal layout documented by Microsoft and the
**General settings** and **Stack settings** tabs shown in your screenshot.
Portal layouts can vary by app type and may change.

The Azure App Service extension uses your Azure account to deploy. The publish
settings file contains credentials; keep it private and do not deploy it.

## 1. Check the App Service

1. In VS Code, open this folder and sign in using the **Azure** icon. The
   **Python** and **Azure App Service** extensions should be installed.
2. In the [Azure portal](https://portal.azure.com/), open **App Services**
   and select the target app, **Prosper**. Confirm that it is the intended
   subscription and app before making changes.
3. Check its operating system on **Overview**, then select **Settings >
   Configuration > Stack settings**. Confirm that it is a **Linux** code app
   with a supported **Python** runtime, such as Python 3.12. If a
   **Startup Command** field is shown, leave it empty so App Service detects
   the root `app.py`. Save any changes.

   Built-in Python on Windows App Service is not supported. If the existing
   app is Windows or a container app, stop and choose an appropriate Linux
   Python App Service instead; do not assume that changing a stack setting
   converts the existing app. Changing the runtime or replacing an existing
   deployment can affect the current app.

## 2. Add application settings

1. Select **Settings > Environment variables > App settings**.
2. Select **Add**. In the **Add/Edit application setting** dialog, enter one
   name in **Name** and its corresponding value in **Value**. Select **Apply**
   in the dialog. Repeat for each setting. Do not enter `=`, quotes, or spaces
   in a setting name.

   | Name | Value |
   | --- | --- |
   | `SCM_DO_BUILD_DURING_DEPLOYMENT` | `true` |
   | `PROSPER_ADMIN_PASSWORD` | A long, unique random password |
   | `WEB_CONCURRENCY` | `1` |

   The dashboard login username is `admin` (or `PROSPER_ADMIN_USERNAME`). This
   setting only creates the first account; later password changes and Telegram
   resets are stored in `/home/prosper/auth.json`. The older
   `PROSPER_DASHBOARD_PASSWORD` setting is still accepted in its place. Keep the
   password private. For
   Linux app settings, escape special characters as required by the operating
   system; see Microsoft's [app settings guidance](https://learn.microsoft.com/en-us/azure/app-service/configure-common#configure-app-settings).
3. For live Angel One data, add these four settings individually with their
   respective credentials: `ANGEL_API_KEY`, `ANGEL_CLIENT_ID`,
   `ANGEL_PASSWORD`, and `ANGEL_TOTP_SECRET`. Without all four, the dashboard
   starts in demo mode.
4. If those integrations are used, optionally add `TG_BOT_TOKEN`, `TG_CHAT_ID`,
   `PAPER_TRADER_URL`, and `SIGNAL_SECRET`. Setting a value does not itself
   enable an integration; the dashboard settings must also enable it.
5. After adding all entries, select **Apply** on the **Environment variables**
   page as well and confirm any restart prompt. Changing app settings restarts
   the app. Without a dashboard password (or an existing `auth.json`) the Azure
   app does not start; the published default password is never used on Azure.

If the portal rejects a name, select the entire **Name** field, delete it, and
type the name again without leading or trailing spaces or invisible characters.
Do not share setting values or screenshots showing secrets. The local
`config.json` and `.env` are intentionally excluded from VS Code ZIP deployment.

## 3. Configure security and availability

1. Go to **Settings > Configuration > General settings**. Turn on **HTTPS
   only** and save; it was already enabled in the screenshot. The dashboard's
   password authentication must not be used over HTTP. You can additionally
   configure **Settings > Authentication** to restrict access through an
   identity provider.
2. On the same **General settings** tab, enable **Always on** if your plan
   supports it. The screenshot shows it disabled with a message that a Basic
   or higher App Service plan is required. Without Always on, the app can be
   unloaded after inactivity and its background engine can stop. Upgrading a
   plan may increase cost and affect other apps sharing it; review this before
   changing the plan. Restarts and deployments still interrupt the engine.
3. Use **Settings > Instances** to inspect the running instances. Ensure the
   plan's scale-out settings and autoscale rules keep this app at **one
   instance**. Keep `WEB_CONCURRENCY` set to `1` and do not configure additional
   Gunicorn workers. The engine is in memory and runs once per worker;
   multiple workers or instances can duplicate signals or conflict over
   SQLite. Changing plan scaling can affect other apps on the same plan.

## 4. Deploy and check

1. Build the React web app so it is included in the deployment (skip this if
   you only use the classic dashboard; `/app` then shows a "not built"
   message):

   ```powershell
   cd frontend; npm ci; npm run build; cd ..
   ```

   The deployment uploads `frontend/dist` and excludes `frontend/node_modules`
   (see `appService.zipIgnorePattern` in `.vscode/settings.example.json`; add the
   `frontend/node_modules{,/**}` entry to an existing `settings.json` if it is
   missing, or about 160 MB of build tools is uploaded). Before deploying, also
   add `auth.json`, `auth.tmp`, `.prosper_secret`, and `telegram_open_signals.*`
   to an existing `appService.zipIgnorePattern` in `.vscode/settings.json`.
   These local account, session-key and signal files must not be uploaded.
   The example settings include these exclusions.
2. In VS Code, press **Ctrl+Shift+P**, run **Azure App Service: Deploy to Web
   App...**, and select this project folder if prompted. Alternatively,
   right-click the project folder in Explorer or the web app in the Azure
   **Resources** view and select **Deploy to Web App...**.
   Choose the correct subscription and app, then confirm. This replaces the
   existing app's deployed files.
3. Wait for deployment to finish and select **Browse Website**. Sign in on the
   login page with username `admin` and the password configured above. The new web app is
   at `/app/` on the same site and uses the same login.
4. Verify that the dashboard updates and, if live credentials were configured,
   check the displayed source and warnings. Review App Service deployment and
   application logs if startup fails.

If the command is missing, open **Extensions** and check that **Azure App
Service** (`ms-azuretools.vscode-azureappservice`) is installed and enabled in
the current VS Code window. Run **Developer: Reload Window** from the Command
Palette, then try again. Sign in through the Azure view if prompted.

Azure uses HTTP polling for browser updates; the separate local WebSocket server
is used only for local browsing. State files and the trade database are created
under `/home/prosper`, outside the deployed application directory. Existing
local state is not uploaded automatically. If you need it, back it up and
transfer it separately through a secure channel after reviewing its contents.
`/home` storage is shared between instances, but this application must still
run on one instance; use an external database and separately managed worker
before scaling it. Maintain independent backups.

`start_app.bat` remains the local Windows launcher. The optional
`telegram_notifier` module is not present in this folder, so its special
entry/exit and summary notifications are unavailable unless supplied separately.

## Optional: create a new Python web app with PowerShell

These commands create a **new** Linux Python web app; they do not rename or
deploy the existing Prosper app. A B1 plan incurs charges. Install the Azure
CLI, sign in with `az login`, and make sure the resource group exists in the
selected subscription. Replace the subscription ID and app name below; the app
name must be globally unique.

If the plan does not already exist, create a Linux B1 plan in the appropriate
region:

```powershell
az appservice plan create --subscription "<subscription-id>" `
  --resource-group "ProsperApp-rg" --name "ProsperApp-b1-plan" `
  --location "southindia" --sku B1 --is-linux
```

Then create and configure the app:

```powershell
& {
    $subscription = "<subscription-id>"
    $rg   = "ProsperApp-rg"
    $plan = "ProsperApp-b1-plan"
    $app  = "prosperio"  # Must be globally unique

    $planInfo = az appservice plan show --subscription $subscription `
        --name $plan --resource-group $rg -o json | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Could not read the App Service plan." }
    if (-not $planInfo.kind) { throw "The plan's operating system could not be determined." }
    if (($planInfo.kind -split ',') -notcontains 'linux') {
        throw "The plan must be Linux. Reported kind: $($planInfo.kind)"
    }

    az webapp create --subscription $subscription --name $app `
        --resource-group $rg --plan $plan --runtime "PYTHON:3.12" -o none
    if ($LASTEXITCODE -ne 0) { throw "Web app creation failed." }

    az webapp update --subscription $subscription --name $app `
        --resource-group $rg --set httpsOnly=true -o none
    if ($LASTEXITCODE -ne 0) { throw "Could not enable HTTPS only." }

    az webapp config set --subscription $subscription --name $app `
        --resource-group $rg --always-on true -o none
    if ($LASTEXITCODE -ne 0) { throw "Could not enable Always On." }

    az webapp config appsettings set --subscription $subscription --name $app `
        --resource-group $rg --settings `
        SCM_DO_BUILD_DURING_DEPLOYMENT=true WEB_CONCURRENCY=1 `
        WEBSITE_TIME_ZONE=Asia/Kolkata -o none
    if ($LASTEXITCODE -ne 0) { throw "Could not set app settings." }

    az webapp show --subscription $subscription --name $app `
        --resource-group $rg --query defaultHostName -o tsv
}
```

Before deploying Prosper to the new app, set
`PROSPER_ADMIN_PASSWORD` and any required integration settings through
**Settings > Environment variables**, as described above. Then deploy from
VS Code, selecting the new app. Azure may generate a hostname with a unique
suffix; use the hostname printed by the command.

## Microsoft references

- [Configure App Service settings in the Azure portal](https://learn.microsoft.com/en-us/azure/app-service/configure-common)
- [Configure Python apps on Linux App Service](https://learn.microsoft.com/en-us/azure/app-service/configure-language-python)
- [App Service plans and scaling](https://learn.microsoft.com/en-us/azure/app-service/overview-hosting-plans)
