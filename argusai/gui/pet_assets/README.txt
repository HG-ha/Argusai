ArgusAI Chinese dragon companion.
Character animation: FilmOS / Seedance 2.5 and MiniMax H3, generated for this project.
Seven activity states, drag intro and release, plus four independent directional drag loops.
320 x 320 RGBA animated WebP; ~30 FPS (~33 ms per frame).
Note: drag-start.webp and drag.webp are kept because build.py lists all 14 .webp files as required packaged data.
Green-screen keyed, fixed per-clip scale, shared body palette and baseline.
Malformed transition intervals are excluded. Directional loops keep one shared fixed scale.
Loop closure uses the selected real-motion interval followed by its reverse.
Production sources and validation receipts are maintained outside the package.
No API credentials or personal application settings are packaged.
