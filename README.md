# AuraLens

Progetto AuraLens pronto per Vercel/GitHub con frontend Vite e backend Flask in funzione serverless.

## Avvio locale frontend

```bash
npm install
npm run dev
```

## Avvio locale backend

```bash
pip install -r requirements.txt
python server.py
```

Il frontend Vite usa il proxy `/api` verso `http://localhost:5000`.

## Deploy su Vercel

1. Carica la cartella su GitHub.
2. Importa il repository su Vercel.
3. In Vercel imposta le Environment Variables:
   - `SERPAPI_KEY`
   - `FLASK_SECRET`
   - `GOOGLE_CLIENT_ID` facoltativo
   - `ADMIN_EMAIL` facoltativo
4. Deploy.

`node_modules`, `dist` e `.env` non devono essere caricati su GitHub.

Nota: su Vercel il file database JSON è temporaneo perché le funzioni serverless non hanno storage persistente. Per produzione serve un database esterno, per esempio Supabase, Neon, Firebase o MongoDB Atlas.
