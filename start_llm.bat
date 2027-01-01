@echo off
rem Nocturne dedicated chat model (Gemma 4 31B uncensored) on port 8238.
rem Separate from the Seija bot's server (8237), which the bot stops when idle.
rem While this runs, the Seija bot treats the GPU as busy and chats on the CPU.
title Nocturne LLM :8238
"D:\Claude\ai-infra\muken\llama-prism-b10743\llama-server.exe" -m "D:\Claude\seija-bot\discord_bot\models\gemma4_31b\Gemma4-31B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf" --host 127.0.0.1 --port 8238 -ngl 99 -fa on -c 16384 --parallel 1 --jinja -ctk q8_0 -ctv q8_0 --swa-full
