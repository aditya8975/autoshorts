"""ONE-TIME helper: obtain a YouTube refresh token for the upload scope.

1. Google Cloud Console > create project > enable "YouTube Data API v3".
2. OAuth consent screen: External, add yourself as a Test user. (Publish the app to Production later so the
   refresh token does not expire after 7 days - see README.)
3. Credentials > Create OAuth client ID > "Desktop app" > download JSON as client_secret.json next to this file.
4. python scripts/get_youtube_token.py   (a browser opens: log in with the YouTube channel's Google account)
5. Copy the three printed values into GitHub secrets.
"""
import json
import pathlib
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
path = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "client_secret.json")
if not path.exists():
    sys.exit(f"{path} not found - see the steps at the top of this file")

flow = InstalledAppFlow.from_client_secrets_file(str(path), SCOPES)
creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
info = json.loads(path.read_text())
c = info.get("installed") or info.get("web")
print("\nAdd these as GitHub repository secrets:\n")
print("YT_CLIENT_ID     =", c["client_id"])
print("YT_CLIENT_SECRET =", c["client_secret"])
print("YT_REFRESH_TOKEN =", creds.refresh_token)
