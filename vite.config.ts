import { cpSync, existsSync, rmSync } from 'node:fs';
import { defineConfig, type Plugin } from 'vite';

/**
 * The Scenic Walk-in Guide (beijing-echo-scenic) ships as prebuilt static
 * assets committed at prebuilt/walk. Cloudflare's CI only runs `vite build`,
 * so this hook copies them into dist/walk right after the main write —
 * no sibling repo or extra build step needed on CI.
 */
function copyWalk(): Plugin {
  return {
    name: 'copy-prebuilt-walk',
    closeBundle() {
      const src = 'prebuilt/walk';
      if (!existsSync(src)) return;
      rmSync('dist/walk', { recursive: true, force: true });
      cpSync(src, 'dist/walk', { recursive: true });
    },
  };
}

export default defineConfig({
  // content/ holds the runtime assets (spots.json, images, gallery, icons,
  // manifest) that the app fetches — ship them with the build so the deployed
  // site serves real files instead of SPA fallbacks.
  publicDir: 'content',
  plugins: [copyWalk()],
});
