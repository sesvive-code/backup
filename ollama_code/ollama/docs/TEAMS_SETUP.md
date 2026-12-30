# Connect Teams to your MCP agent

This integration sends messages as your signed-in Microsoft work/school account, using delegated Microsoft Graph permissions. It supports existing chats and channels. It does not create new chats from an email address.

1. Sign in to https://entra.microsoft.com/ with your organization account.
2. Open **Identity > Applications > App registrations > New registration** (or search for **App registrations**).
3. Name the app `School MCP Agent`. Choose **Accounts in this organizational directory only**, then **Register**.
4. From **Overview**, copy the **Application (client) ID** and **Directory (tenant) ID**.
5. Open **Authentication > Add a platform > Mobile and desktop applications**. Add the redirect URI `http://localhost` and save. This script uses browser sign-in; MSAL selects a free local port automatically. No client secret is needed.
6. Open **API permissions > Add a permission > Microsoft Graph > Delegated permissions**. Add:
   - `Chat.ReadBasic` — identify your existing chats and members.
   - `Chat.Read` — read messages in chats the signed-in account can access.
   - `ChannelMessage.Read.All` — read channel messages the account can access; tenant consent policy may require administrator approval.
   - `ChatMessage.Send` — send chat messages.
   - `Team.ReadBasic.All` — list teams you joined.
   - `Channel.ReadBasic.All` — identify channels.
   - `ChannelMessage.Send` — post channel messages.
   - `Channel.Create` — create standard channels visible to all members of a selected team.
7. If your organization's consent policy requires administrator approval, ask your Microsoft 365 administrator to approve these permissions. An organization that blocks app registration or sign-in requires administrator assistance.
8. Create `secrets/` if needed (`mkdir -p secrets`). Copy `config/teams_config.example.json` to `secrets/teams_config.json`, then replace its values with your client ID and tenant ID. Do not enter a Gmail OAuth client ID here.
9. From this project folder, run:

   ```sh
   .venv/bin/python -m pip install -r requirements/teams.txt
   .venv/bin/python -m integrations.teams_tools
   ```

10. Complete sign-in in the browser opened by MSAL, using your Teams work/school account, and grant the requested access. Setup saves a private local `secrets/teams_token.json` file; it sends no messages.
11. Restart:

    ```sh
    .venv/bin/python -m assistant.mcp_agent
    ```

Try:
- `List my Teams.`
- `Create a standard channel named AI Updates in the team <exact team name>.`
- `List my Teams chats.`
- `Send a Teams chat message to <person from the chat list>: Hello from my AI agent.`
- `List my Teams and their channels.`
- `Post Hello from my AI agent to the General channel in <team name>.`

The agent must resolve the destination using the list tools and ask you when multiple matches exist. It sends only on an explicit user request. A successful result includes a real Microsoft Graph message ID; it does not confirm anyone has read the message. Failed or uncertain sends are not automatically retried. Check Teams before trying again to avoid duplicates.

Tokens stay on disk with owner-only permissions and are excluded from Git. Run `teams_tools.py` again if sign-in expires. To switch accounts, delete `teams_token.json` and sign in again. Retrieved Teams names and membership details go to the Ollama model configured for your agent.

Official references:
- https://learn.microsoft.com/en-us/graph/api/channel-post?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/chatmessage-post?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens

The React app exposes configuration/validation under **Connected tools**, and the full MCP assistant under **Assistant → Live tools**. Existing cached authorizations may need sign-in again after adding the read scopes above. Configuration/status does not read messages or send anything.
