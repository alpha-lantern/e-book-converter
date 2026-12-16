/**
 * Synthetic sample content for the mock backend. Written for this project;
 * contains no client material.
 */
import type { CodexBlock, CodexManifest } from '@codex/ui/types';

const BOX = { x0: 0, y0: 0, x1: 0, y1: 0 };

function block(id: string, type: CodexBlock['type'], content: string, extra: Partial<CodexBlock> = {}): CodexBlock {
  return { id, type, content, bbox: BOX, page: 1, ...extra };
}

export function gardenGuide(): CodexManifest {
  return {
    version: '1.0',
    meta: {
      title: 'A Field Guide to Quiet Gardens',
      author: 'Mara Ellison',
      description: 'Small, low-effort gardens for balconies, yards and shared courtyards.',
      base_size: 12,
      chapters: [
        { title: 'Starting small', page: 1 },
        { title: 'Plants that forgive', page: 3 },
      ],
      warnings: [],
    },
    blocks: [
      block('g-title', 'h1', 'A Field Guide to Quiet Gardens', { level: 1 }),
      block('g-intro', 'p', 'A quiet garden asks for **little attention** and gives back a place to *slow down*.'),
      block('g-ch1', 'h2', 'Starting small', { level: 2 }),
      block('g-ch1-p1', 'p', 'Begin with one container and one plant you already like. Water it on the same day each week.'),
      block('g-ch1-l1', 'li', 'Pick a spot with at least four hours of light.', { list: { ordered: true, list_id: 1, depth: 0 } }),
      block('g-ch1-l2', 'li', 'Use a pot with a drainage hole.', { list: { ordered: true, list_id: 1, depth: 0 } }),
      block('g-ch1-l3', 'li', 'Add a saucer so the floor stays dry.', { list: { ordered: true, list_id: 1, depth: 0 } }),
      block('g-fig1', 'image', '', { src: 'assets/fig-balcony.webp', alt: 'Three clay pots on a narrow balcony rail', aspect_ratio: 1.5, page: 2 }),
      block('g-cap1', 'caption', 'A three-pot balcony layout.', { page: 2 }),
      block('g-ch1-s1', 'h3', 'Choosing a container', { level: 3, page: 2 }),
      block('g-ch1-s1-p', 'p', 'Terracotta breathes and dries quickly; glazed pots hold water longer. Both work.', { page: 2 }),
      block('g-ch2', 'h2', 'Plants that forgive', { level: 2, page: 3 }),
      block('g-ch2-p1', 'p', 'Herbs such as thyme and rosemary tolerate a missed watering. Ferns prefer shade and steady moisture.', { page: 3 }),
      block('g-ch2-s1', 'h3', 'Herbs', { level: 3, page: 3 }),
      block('g-ch2-s1-p', 'p', 'Harvest often: cutting encourages new growth.', { page: 3 }),
      block('g-ch2-s2', 'h3', 'Shade lovers', { level: 3, page: 4 }),
      block('g-ch2-s2-p', 'p', 'A north-facing corner suits ferns, hostas and moss.', { page: 4 }),
    ],
    assets: {},
  };
}

export function breadNotes(): CodexManifest {
  return {
    version: '1.0',
    meta: {
      title: 'Weeknight Bread Notes',
      author: 'Tomas Reyes',
      description: 'A short notebook on simple loaves that fit around a working day.',
      base_size: 11,
      chapters: [{ title: 'The basic loaf', page: 1 }],
      warnings: [],
    },
    blocks: [
      block('b-title', 'h1', 'Weeknight Bread Notes', { level: 1 }),
      block('b-ch1', 'h2', 'The basic loaf', { level: 2 }),
      block('b-ch1-p1', 'p', 'Mix 500 g flour, 350 g water, 10 g salt and a pinch of yeast. Rest overnight in the fridge.'),
      block('b-ch1-p2', 'p', 'Shape in the morning, bake in the evening. ***That is the whole method.***'),
      block('b-ch2', 'h2', 'When things go wrong', { level: 2, page: 2 }),
      block('b-ch2-l1', 'li', 'Flat loaf: the dough rested too long.', { list: { ordered: false, list_id: 2, depth: 0 }, page: 2 }),
      block('b-ch2-l2', 'li', 'Dense crumb: the dough rested too little.', { list: { ordered: false, list_id: 2, depth: 0 }, page: 2 }),
    ],
    assets: {},
  };
}

/** Manifest the mock "parser" produces for an uploaded PDF. */
export function convertedManifest(title: string): CodexManifest {
  return {
    version: '1.0',
    meta: { title, author: '', base_size: 12, chapters: [{ title: 'Chapter 1', page: 1 }], warnings: [] },
    blocks: [
      block('u-title', 'h1', title, { level: 1 }),
      block('u-ch1', 'h2', 'Chapter 1', { level: 2 }),
      block('u-p1', 'p', 'This is placeholder text produced by the demo converter. Your real PDF text appears here.'),
      block('u-ch2', 'h2', 'Chapter 2', { level: 2, page: 2 }),
      block('u-p2', 'p', 'Headings in the outline on the left jump to their place in the book.', { page: 2 }),
    ],
    assets: {},
  };
}
