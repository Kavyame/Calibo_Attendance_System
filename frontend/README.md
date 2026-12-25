# Calibo AI Academy frontend

The React client supports login, profile, sign-out, password changes and recovery. Each role currently lands on My account. The token stays in memory, so refreshing requires a new sign-in.

## Local development

Use Node.js 24 and npm. To serve both the built page and the API on one port, run these commands from the repository root with the Python virtual environment active.

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
python -m backend
```

Open [the built sign-in page](http://127.0.0.1:8000/). FastAPI serves the contents of `frontend/dist` when the build exists at startup. Rebuild after changing React code. Run `ci` only on a fresh checkout or after a dependency update.

For live editing, keep FastAPI running and start Vite in a second terminal from the repository root.

```powershell
cd frontend
npm.cmd run dev
```

Open [the development page](http://127.0.0.1:5173/). Keep this terminal open while using port 5173. Vite forwards `/auth/` requests directly to FastAPI on port 8000. For a different development server, set `CALIBO_API` to its base URL before starting Vite.

Keep MySQL and SMTP settings in the backend only. See [email recovery](../docs/api.md#recovering-a-forgotten-password) for setup. Without SMTP, the recovery page displays the server's configuration message.

## Checks

Run `npm.cmd test` for the API client tests and `npm.cmd run build` for a production build. The tests simulate HTTP responses and do not change academy accounts.
