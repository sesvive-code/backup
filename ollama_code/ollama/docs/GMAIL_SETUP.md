# Connect Gmail to the local MCP agent

1. Open https://console.cloud.google.com/ and select or create a project.
2. Enable the **Gmail API**.
3. Configure **Google Auth Platform** branding, audience, and data access. For an external app in testing, add your Gmail address as a test user. Request `gmail.readonly` and `gmail.send` scopes.
4. Create an OAuth client with application type **Desktop app**. Create `secrets/` if needed and download its JSON as `secrets/gmail_credentials.json`.
5. Install dependencies and sign in:

   ```sh
   .venv/bin/python -m pip install -r requirements/gmail.txt
   .venv/bin/python -m integrations.gmail_tools
   ```

   Complete Google's consent screen in your browser. The local sign-in script saves `secrets/gmail_token.json`; MCP tools reuse it without launching a browser.
6. Restart the agent:

   ```sh
   .venv/bin/python -m assistant.mcp_agent
   ```

Try: “Show my latest unread emails”, “Find emails from someone@example.com”, or “Send an email to someone@example.com with subject Meeting and body Can we meet tomorrow?”

Credentials and tokens stay local and are excluded from Git. Do not share them. Retrieved email content is passed to the Ollama model configured for this agent. No email is sent during setup.

If Google revokes or expires the authorization, remove `secrets/gmail_token.json` and run the sign-in script again. External apps in testing may require periodic reauthorization.

Official setup guide: https://developers.google.com/workspace/gmail/api/quickstart/python
