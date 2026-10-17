# Project instructions

- Do not run git add or git commit. The user manages staging and commits.
- Use the existing Conda environment repo for running and checking this project.
- Keep runtime, models, tools and context modules separate.
- Keep main.py directly runnable in the IDE; configuration belongs in .env.
- Preserve user changes and never print or overwrite .env credentials.
- ModelClient is concrete. Keep both API request branches in ModelClient.complete(); helper modules only convert data.
- Require explicit REPOHARNESS_API_FORMAT; do not infer the protocol.
