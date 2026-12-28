/**
 * Real PDF.js (the same loader the panel uses) on a multi-page PDF: pages are counted and sized, and a page is
 * rendered into a canvas (@napi-rs/canvas, which pdfjs-dist installs for Node) with the expected pixels.
 */
import { createCanvas } from '@napi-rs/canvas';
import { describe, expect, it, vi } from 'vitest';

// In the browser Vite serves the worker at a same-origin URL; under Node point the same import at the file.
vi.mock('pdfjs-dist/legacy/build/pdf.worker.min.mjs?url', async () => {
  const { pathToFileURL, fileURLToPath } = await import('node:url');
  const { resolve, dirname } = await import('node:path');
  const here = dirname(fileURLToPath(import.meta.url));
  return { default: pathToFileURL(resolve(here, '../../../node_modules/pdfjs-dist/legacy/build/pdf.worker.min.mjs')).href };
});

import { openPdf } from './pdfjs';

/** A small valid PDF: one A4 page per colour, each with a filled square; offsets computed for the xref. */
const buildPdf = (colours: [number, number, number][]): ArrayBuffer => {
  const objects: string[] = [];
  const pageIds = colours.map((_, i) => 3 + i * 2);
  objects[1] = '<< /Type /Catalog /Pages 2 0 R >>';
  objects[2] = `<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(' ')}] /Count ${colours.length} >>`;
  colours.forEach(([r, g, b], i) => {
    const stream = `${r} ${g} ${b} rg 100 400 300 300 re f`;
    objects[3 + i * 2] = `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents ${4 + i * 2} 0 R >>`;
    objects[4 + i * 2] = `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`;
  });
  let pdf = '%PDF-1.4\n';
  const offsets: number[] = [];
  for (let id = 1; id < objects.length; id += 1) {
    offsets[id] = pdf.length;
    pdf += `${id} 0 obj\n${objects[id]}\nendobj\n`;
  }
  const xref = pdf.length;
  pdf += `xref\n0 ${objects.length}\n0000000000 65535 f \n`;
  for (let id = 1; id < objects.length; id += 1) pdf += `${String(offsets[id]).padStart(10, '0')} 00000 n \n`;
  pdf += `trailer\n<< /Size ${objects.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return new TextEncoder().encode(pdf).buffer as ArrayBuffer;
};

describe('PDF rendering with PDF.js', () => {
  it('opens a multi-page preview, sizes every page and renders page content', async () => {
    const { doc, close } = await openPdf(buildPdf([[1, 0, 0], [0, 0, 1], [0, 0.5, 0]]));
    try {
      expect(doc.numPages).toBe(3);
      for (let number = 1; number <= 3; number += 1) {
        const viewport = (await doc.getPage(number)).getViewport({ scale: 1 });
        expect([Math.round(viewport.width), Math.round(viewport.height)]).toEqual([595, 842]);
      }

      const page = await doc.getPage(2);
      const viewport = page.getViewport({ scale: 0.5 });
      const canvas = createCanvas(Math.floor(viewport.width), Math.floor(viewport.height));
      await page.render({ canvas: canvas as unknown as HTMLCanvasElement, viewport }).promise;
      const context = canvas.getContext('2d');
      // PDF y=400..700 → canvas y=(842-700)*0.5..(842-400)*0.5 = 71..221; x=100..400 → 50..200.
      const inside = context.getImageData(125, 150, 1, 1).data;
      expect([inside[0], inside[1], inside[2]]).toEqual([0, 0, 255]);
      const outside = context.getImageData(10, 10, 1, 1).data;
      expect(outside[2] === 255 && outside[0] === 0).toBe(false);
    } finally {
      await close();
    }
  });

  it('rejects bytes that are not a PDF', async () => {
    await expect(openPdf(new TextEncoder().encode('not a pdf').buffer as ArrayBuffer)).rejects.toThrow();
  });
});
