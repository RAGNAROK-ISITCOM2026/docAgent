"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/**
 * Primary navigation. It is a client component for one reason: `aria-current="page"` has to
 * name the surface actually on screen, and the styling follows that attribute rather than
 * duplicating the decision in CSS.
 *
 * It holds no identity and no permission. Which entries exist is the layout's call — a link the
 * viewer may not follow is still refused by the BFF and by the API.
 */
/** Line glyphs beside each label. Decorative: the label is the name, so they are hidden from
 *  the accessibility tree. */
const ICONS = {
  workspace: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  privacy: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
  // A list with a tick: things a human still has to decide on.
  review: "M4 6h9M4 12h9M4 18h6M16 7.5l2 2 4-4",
  // Sliders rather than a cog: what is configured here is policy, not a machine setting.
  admin: "M5 7h14M5 12h14M5 17h14M9 5v4M15 10v4M11 15v4",
  // A baseline rule with uneven marks over it, one of them barely there. Deliberately not a
  // rising chart: most of what that surface reports is `unmeasured`, and a growth glyph would
  // promise the opposite of what the page says.
  evaluation: "M4 19h16M7 19v-5M12 19v-9M17 15.5v-2.5M17 19v-1",
} as const;

export function AppNav({
  label,
  items,
}: {
  label: string;
  items: readonly {
    readonly href: string;
    readonly label: string;
    readonly icon?: keyof typeof ICONS;
  }[];
}) {
  const pathname = usePathname();

  return (
    <nav aria-label={label}>
      <ul>
        {items.map((item) => {
          // A child route keeps its section marked: /workspace/<id> is still Workspace.
          const current =
            pathname === item.href || pathname.startsWith(`${item.href}/`);
          return (
            <li key={item.href}>
              <Link
                className="rail-link"
                href={item.href}
                {...(current ? { "aria-current": "page" as const } : {})}
              >
                {item.icon ? (
                  <svg
                    className="rail-icon"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                    focusable="false"
                  >
                    <path d={ICONS[item.icon]} />
                  </svg>
                ) : null}
                <span>{item.label}</span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
