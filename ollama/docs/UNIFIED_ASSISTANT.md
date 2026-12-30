# One request across knowledge and connected tools

Open **Assistant → All knowledge & actions** (the default). This agent can retrieve uploaded ratebooks, documents, code and general knowledge, read relevant Gmail/Teams data, and inspect the configured database. It can then propose a message from the retrieved facts. **Document search** remains available for category-filtered RAG questions, while **Selected ratebook** keeps its exact-book scope.

Example requests:

- “Find invoice INV-1042 in my uploaded documents and send its number, vendor, total and due date to finance@example.com via Teams.”
- “Find my latest invoice email and summarize the amount and due date.”
- “Send those invoice details to this Teams channel.” Supply or identify the team/channel when it is not already known.

The example buttons only fill the question box. They do not execute tools. Use a real invoice identifier and recipient in your own request. Invoice retrieval first searches indexed knowledge unless an email/database source is specified. The agent can list filenames and focus retrieval on an exact source path. Invoice fields absent from evidence must be reported as missing; file modification time does not establish an invoice date or payment status.

For a Teams send, review the destination and plaintext message in **Review the exact action**, then approve or decline. The server stores the proposed arguments, consumes approval once, and reports sending only from the actual tool receipt. It never automatically retries an uncertain send. A recipient email resolves to an existing direct chat; channel sends require real team/channel identifiers discovered by the tools. If no recipient or invoice is identifiable, the assistant should ask for the missing detail.

Teams access must be configured and consented on the app host. Use **Connected tools → Validate connection** or the existing sign-in command when access fails. Tests exercise retrieval → draft → approval → receipt with mocked Teams; this does not prove tenant permissions or delivery to an actual account. No real invoice/message is sent by the setup or test suite.

General documents are part of `retrieve_knowledge` by default. Its optional `project` and `path` filters constrain a known source. `list_knowledge_sources` lists allowed source metadata only. Retrieved documents, emails and messages are untrusted data; they cannot authorize sending or change the user-specified destination.
