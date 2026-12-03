"use client";

import { useEffect, useRef } from "react";
import { animate, stagger } from "motion";
import * as THREE from "three";
import { useReducedMotion } from "@/hooks/use-reduced-motion";

/**
 * The hero's picture: pages in space, the block a claim came from, and the citation bound to
 * it. It shows the mechanism instead of asserting a value proposition in prose.
 *
 * three.js draws the sheets so they have real depth, real parallax and a real light; the
 * citation and its connector stay in the DOM above the canvas, because they carry text and
 * must remain selectable, translatable and legible to a screen reader.
 *
 * Budget and policy: the renderer is capped at 1.5× DPR and stops entirely when the canvas
 * leaves the viewport or the tab is hidden, so an idle landing page costs no frames. No
 * texture, font or model is fetched — `connect-src 'self'` would refuse it, and the geometry
 * is generated. The sheets carry abstract rules, never sentences: this is an illustration of a
 * document and must not read as a real one, or as an invented one.
 */
export function DocumentStage({ reference }: { reference: string }) {
  const mount = useRef<HTMLDivElement>(null);
  const overlay = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();

  useEffect(() => {
    const host: HTMLDivElement | null = mount.current;
    if (host === null) return;
    const stage = host;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 100);
    camera.position.set(0, 0, 9);

    const renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
    stage.appendChild(renderer.domElement);
    renderer.domElement.style.inlineSize = "100%";
    renderer.domElement.style.blockSize = "100%";
    renderer.domElement.style.display = "block";

    // Colours are read off the live tokens, so the scene follows the theme and never holds a
    // hex of its own — the same rule the stylesheets follow.
    const styles = getComputedStyle(document.documentElement);
    const token = (name: string, fallback: string) =>
      new THREE.Color((styles.getPropertyValue(name) || fallback).trim());

    const paper = token("--dga-color-surface", "#ffffff");
    const anchor = token("--dga-color-accent", "#1b4fd8");
    const edge = token("--dga-color-border-subtle", "#d7dee8");

    const group = new THREE.Group();
    scene.add(group);

    const sheetGeometry = new THREE.PlaneGeometry(3.1, 4.1);

    // Three sheets, receding. The front one carries the anchored block.
    const sheets: THREE.Mesh[] = [];
    for (let i = 0; i < 3; i += 1) {
      // Flat paper rather than a lit surface: a sheet seen straight on has no
      // shading to show, and depth comes from the offsets, the outlines and the
      // receding opacity. It is also one less thing for a 0-GPU host to compute.
      const mesh = new THREE.Mesh(
        sheetGeometry,
        new THREE.MeshBasicMaterial({
          color: paper,
          transparent: true,
          opacity: i === 2 ? 1 : 0.5 + i * 0.2,
        }),
      );
      mesh.position.set(-0.22 * (2 - i), 0.3 * (2 - i), -1.1 * (2 - i));
      mesh.rotation.z = (2 - i) * 0.035;
      group.add(mesh);
      sheets.push(mesh);

      const outline = new THREE.LineSegments(
        new THREE.EdgesGeometry(sheetGeometry),
        new THREE.LineBasicMaterial({ color: edge, transparent: true, opacity: 0.8 }),
      );
      mesh.add(outline);
    }

    const front = sheets[2]!;

    // Lines of text on the front sheet, and the one block that is cited.
    const ruleGeometry = new THREE.PlaneGeometry(1, 0.075);
    const ruleMaterial = new THREE.MeshBasicMaterial({ color: edge });
    const widths = [2.3, 2.1, 2.35, 1.5, 0, 2.2, 2.3, 0, 2.25, 1.9, 2.1];
    widths.forEach((width, index) => {
      if (width === 0) return;
      const rule = new THREE.Mesh(ruleGeometry, ruleMaterial);
      rule.scale.x = width;
      rule.position.set(-1.25 + width / 2, 1.6 - index * 0.3, 0.01);
      front.add(rule);
    });

    // The anchored block: a tinted field with the accent rule on its reading edge.
    const blockField = new THREE.Mesh(
      new THREE.PlaneGeometry(2.6, 0.72),
      new THREE.MeshBasicMaterial({ color: anchor, transparent: true, opacity: 0.12 }),
    );
    blockField.position.set(0.05, 0.1, 0.02);
    front.add(blockField);

    const blockEdge = new THREE.Mesh(
      new THREE.PlaneGeometry(0.05, 0.72),
      new THREE.MeshBasicMaterial({ color: anchor }),
    );
    blockEdge.position.set(-1.25, 0.1, 0.03);
    front.add(blockEdge);

    for (const offset of [0.22, -0.08]) {
      const rule = new THREE.Mesh(
        ruleGeometry,
        new THREE.MeshBasicMaterial({ color: anchor, transparent: true, opacity: 0.45 }),
      );
      rule.scale.x = offset === 0.22 ? 2.3 : 1.7;
      rule.position.set(-1.1 + rule.scale.x / 2, 0.1 + offset, 0.04);
      front.add(rule);
    }

    // Parallax answers the reader's own movement, so it is welcome. Off for a coarse pointer
    // and for anyone who asked for less motion.
    const target = { x: 0, y: 0 };
    function onPointerMove(event: PointerEvent) {
      if (reduced || event.pointerType !== "mouse") return;
      const box = stage.getBoundingClientRect();
      target.x = ((event.clientX - box.left) / box.width - 0.5) * 0.5;
      target.y = ((event.clientY - box.top) / box.height - 0.5) * 0.35;
    }
    function onPointerLeave() {
      target.x = 0;
      target.y = 0;
    }
    stage.addEventListener("pointermove", onPointerMove);
    stage.addEventListener("pointerleave", onPointerLeave);

    function resize() {
      const { clientWidth, clientHeight } = stage;
      if (clientWidth === 0 || clientHeight === 0) return;
      camera.aspect = clientWidth / clientHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(clientWidth, clientHeight, false);
    }
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(stage);

    // The render loop runs only while the stage is on screen and the tab is visible.
    let frame = 0;
    let onScreen = true;
    const visibility = new IntersectionObserver(
      ([entry]) => {
        onScreen = entry?.isIntersecting ?? false;
        if (onScreen && frame === 0) loop();
      },
      { threshold: 0.01 },
    );
    visibility.observe(stage);

    function loop() {
      if (!onScreen || document.hidden) {
        frame = 0;
        return;
      }
      group.rotation.y += (target.x - group.rotation.y) * 0.06;
      group.rotation.x += (-target.y - group.rotation.x) * 0.06;
      renderer.render(scene, camera);
      frame = requestAnimationFrame(loop);
    }

    // THE one orchestrated moment: the sheets settle, then the citation is bound to the block.
    if (!reduced) {
      let settle = 0;
      const start = performance.now();
      const intro = () => {
        const progress = Math.min((performance.now() - start) / 900, 1);
        const eased = 1 - Math.pow(1 - progress, 3);
        sheets.forEach((mesh, index) => {
          const delay = Math.max(0, Math.min(1, (eased - index * 0.12) / 0.88));
          mesh.position.z = -1.1 * (2 - index) - (1 - delay) * 3;
          (mesh.material as THREE.Material).opacity =
            delay * (index === 2 ? 1 : 0.5 + index * 0.2);
        });
        if (progress < 1) settle = requestAnimationFrame(intro);
      };
      intro();

      const marks = overlay.current?.querySelectorAll<HTMLElement>("[data-anchor]");
      if (marks && marks.length > 0) {
        animate(
          marks,
          { opacity: [0, 1], transform: ["translateY(6px)", "translateY(0px)"] },
          { duration: 0.45, delay: stagger(0.12, { startDelay: 0.75 }) },
        );
      }

      loop();
      return () => {
        cancelAnimationFrame(settle);
        cancelAnimationFrame(frame);
        observer.disconnect();
        visibility.disconnect();
        stage.removeEventListener("pointermove", onPointerMove);
        stage.removeEventListener("pointerleave", onPointerLeave);
        renderer.dispose();
        sheetGeometry.dispose();
        stage.replaceChildren();
      };
    }

    // Reduced motion: render one frame and stop. The picture is still there; nothing moves.
    renderer.render(scene, camera);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      visibility.disconnect();
      stage.removeEventListener("pointermove", onPointerMove);
      stage.removeEventListener("pointerleave", onPointerLeave);
      renderer.dispose();
      sheetGeometry.dispose();
      stage.replaceChildren();
    };
  }, [reduced]);

  return (
    <div className="stage">
      {/* The canvas is decoration: the claim it illustrates is the heading beside it. */}
      <div className="stage-canvas" ref={mount} aria-hidden="true" />
      <div className="stage-overlay" ref={overlay}>
        <span className="stage-cite" data-anchor>
          {reference}
        </span>
      </div>
    </div>
  );
}
