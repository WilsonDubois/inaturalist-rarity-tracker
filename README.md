# iNaturalist Rarity Tracker

## What you need

- Windows PowerShell and [Python 3.10 or later](https://www.python.org/downloads/).
- An iNaturalist username and a Google account with edit access to a dedicated Google Sheet.
- A Google Cloud project with the Google Sheets API enabled and a **Desktop app** OAuth client. Follow the [Google Sheets Python quickstart](https://developers.google.com/workspace/sheets/api/quickstart/python) through authorization setup. If your OAuth app uses Testing mode, add your Google account as a test user.

## Setup once

Open PowerShell in the folder with this README and run the setup command.

~~~powershell
.\Setup-Tracker.ps1
~~~

Setup creates a Python virtual environment, installs dependencies, and asks for your iNaturalist username and Google Sheets URL or ID. Then save the downloaded Google Desktop OAuth client as `Credentials/credentials.json` in the tracker folder. The refresh command prompts you to authorize your Google account in a browser the first time it needs access.

If you already keep tracker data in a separate folder, pass that folder to both commands using `-TrackerFolder`. Setup reuses an existing virtual environment and config. For an older tracker with `sheet_id.txt`, you can leave the spreadsheet ID blank when prompted. Keep each account in its own data folder and dedicated spreadsheet.

## First run and everyday refresh

~~~powershell
.\Refresh-Tracker.ps1
~~~

The first successful run reads your full iNaturalist history, scores observations, and saves a local snapshot in `tracker_sync.sqlite3`. It may take several minutes. Run the same command for everyday updates. It fetches new and edited observations, including changed identifications, and reuses rarity scores when the taxon, location, and scoring settings still match. If nothing changed, it skips publishing to Google Sheets. When something changes, it republishes the dashboard and map tables together. Use a dedicated spreadsheet because the tracker manages the output columns on **Species** and **Observations**.

### Full refresh

~~~powershell
.\Refresh-Tracker.ps1 -Full
~~~

Use a full refresh to reconcile observations deleted on iNaturalist or to recheck rarity scores against newer community reports. It reloads the observation history. Saved pin notes live in **Tracker Notes** and survive refreshes. Open the map and click **Reload map** after publishing.

## Set up the private map once

1. Open the existing tracker Google Sheet after the first successful refresh. Confirm the sheet's sharing is restricted to the people you intend to have access to the map data and notes.
2. Choose **Extensions → Apps Script**. In the new project paste the supplied **Code.gs** into the script file. If you already use Apps Script in the sheet, preserve the existing script files and check for duplicate function names, especially **doGet**, before proceeding.
3. Click **+ → HTML**, name it **Index**, and replace the starter content with **Index.html**. Save the project.
4. In the editor's function drop-down select **configureTracker**, then click **Run**. Approve access under the same Google account. This connects the web app to the bound spreadsheet.
5. Choose **Deploy → New deployment → Web app**. Set **Execute as** to **Me** and **Who has access** to **Only myself**. Deploy and copy the web app URL ending in **/exec**. Bookmark it on your phone and computer.
6. Open the URL on both devices while signed in as the deployer. Open the same URL using an incognito window or a second Google account and confirm access is denied. Keep the deployment private if your account does not offer the **Only myself** setting.
7. Tap a marker, open its photo, and save a test note. Reload the map and verify the note is still there. Run another refresh and verify the note remains attached to the same observation.

When you add new observations, run the refresh command and click **Reload map**. Updating data does not require deploying the web app again. Editing Code.gs or Index.html does require deploying a new version. The map uses OpenStreetMap tiles and loads photos from their iNaturalist image hosts.

## Adjust the dashboard

Edit the values in **Settings** and run the refresh again. Defaults are 25 miles, five years, 50 nearby reports, all animal and other taxon groups, and up to 200 dashboard rows. You can also use the **Group** filter in the dashboard heading for a quick view of fish. The filter is reset on refresh.

Each local reporting share divides the nearby reports for the species by nearby reports for its group. Both counts use species-level community observations with open public coordinates during the lookback window and exclude your own observations. The window ends on the refresh date. Scores are computed at each precisely located sighting. The lowest share represents the species. Ties across species use the lower worldwide count, and ties across sightings use the most recent sighting. A zero numerator is shown as zero; a denominator below your minimum leaves the score blank. Worldwide counts are iNaturalist taxon totals.

Dashboard photos come from your ranked sighting or your most recent sighting with a photo. The photo source link identifies the actual photo observation. Wikipedia links appear when iNaturalist supplies a Wikipedia article. Private coordinates are omitted. Obscured coordinates can appear as approximate pins and are skipped for local ranking. The **Tracker Notes** tab stores your personal notes separately by observation ID; the refresh leaves existing notes alone.

## If a refresh fails

The command prints the failed step. The output tabs update in a single spreadsheet batch after the required fetches succeed. The map reload reads the latest published version. If Google rejects an expired token, the command opens a new sign-in flow. Check the spreadsheet ID in tracker_config.json if the output goes to the wrong sheet.

## Files to keep local

The Git ignore rules cover the real configuration, OAuth client, tokens, virtual environment, and databases. Keep those files private. The example configuration and source files are suitable for the repository.

## Verify your setup

- Confirm the first run creates the **Dashboard**, **Tracker Map Data**, **Observations**, and **Species** tabs.
- Run again with no changed observations and check for `No changes to publish`.
- Add or edit an iNaturalist observation, refresh, then check the map and dashboard.
- Open a pin, verify its details and photo when available, and confirm a note survives another map reload.
