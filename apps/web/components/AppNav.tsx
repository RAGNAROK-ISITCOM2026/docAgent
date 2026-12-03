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
export function AppNav({
  label,
  items,
}: {
  label: string;
  items: readonly { readonly href: string; readonly label: string }[];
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
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
