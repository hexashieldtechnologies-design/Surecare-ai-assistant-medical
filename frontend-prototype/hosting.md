# Host the SureCare research demo

Use this repository as the source for the Render Blueprint at the repository root. Render needs access to the repository through its GitHub app.

1. In Render, create a Blueprint using the branch with `render.yaml`. The Blueprint uses a free Python web service.
2. Set `GEMINI_API_KEY` in Render using a dedicated Gemini key for the demo. Create the key in a project with usage limits suitable for the demo. Keep its value out of Git and browser code.
3. For a password-protected demo, add `SURECARE_DEMO_PASSWORD` in Render. Visitors sign in with the username `surecare` and the demo password. With that setting unset, anyone with the link can open the demo.
4. Open the assigned HTTPS URL in a fresh browser session. Run a fictional example and a follow-up. The engine should respond without asking for a Gemini key.

The hosted app accepts up to 30 model submissions per hour and 120 per day per running instance. A follow-up may use multiple Gemini calls. The service uses one worker because active research sessions are held in memory and expire after inactivity or a restart. Render's free service can take time to wake after going idle.

For local use, continue to start `frontend-prototype/server.py`. The hosted entry point uses only the deployment's Gemini key. It does not read the Mac's saved key file or accept keys from visitors.
