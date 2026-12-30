"use client";

import { Search } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { tableRows, type OverviewBox, type Sort, type SortKey } from "@/lib/access-overview";

/** Many workspaces: one row each, searched by name and sorted by name, people or collections. */
export function OverviewTable({ boxes, onInspect }: { boxes: OverviewBox[]; onInspect: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<Sort>({ key: "name", descending: false });
  const rows = tableRows(boxes, query, sort);
  const toggle = (key: SortKey) => setSort((current) => ({ key, descending: current.key === key && !current.descending }));
  const header = (key: SortKey, label: string) => (
    <th scope="col" aria-sort={sort.key === key ? (sort.descending ? "descending" : "ascending") : "none"}>
      <button type="button" className="ao-sort" onClick={() => toggle(key)}>{label}{sort.key === key ? (sort.descending ? " (high to low)" : " (low to high)") : ""}</button>
    </th>
  );
  return (
    <div className="people">
      <label className="people__search" htmlFor="ao-search">
        <Search size={16} aria-hidden="true" />
        <span className="sr-only">Search workspaces</span>
        <input id="ao-search" type="search" placeholder="Search workspaces" value={query} onChange={(event) => setQuery(event.target.value)} />
      </label>
      <div className="ao-scroll">
        <table className="ao-table">
          <caption className="sr-only">Workspaces with the people, groups and folders that have access</caption>
          <thead>
            <tr>{header("name", "Workspace")}{header("people", "People")}<th scope="col">Via groups</th><th scope="col">Groups</th>{header("collections", "Folders")}<th scope="col"><span className="sr-only">Inspect</span></th></tr>
          </thead>
          <tbody>
            {rows.map((box) => {
              const organization = box.kind === "organization";
              return (
                <tr key={box.id}>
                  <th scope="row">{box.name}</th>
                  <td>{organization ? "–" : box.people}</td>
                  <td>{organization ? "–" : box.viaGroups}</td>
                  <td>{organization ? "–" : box.groups}</td>
                  <td>{box.collections}</td>
                  <td><Button variant="secondary" onClick={() => onInspect(box.id)} aria-label={`Inspect ${box.name}`}>Inspect</Button></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {!rows.length && <p className="muted">No workspaces match that search.</p>}
    </div>
  );
}
