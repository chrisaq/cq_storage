<script lang="ts">
  import type { Building, Level, PlacedItem, Point2D, SitePlan } from '../siteplan/schema.ts';
  import { effectiveLevelFootprint, floorLabel } from '../siteplan/schema.ts';
  import {
    buildingBounds, clusterPlacedItems, localToSite, pointInPolygon,
    resolveOverlappingZones, siteToLocal,
  } from '../siteplan/geometry.ts';
  import { renderArchitecturalBaseSvg, renderArchitecturalDefs } from '../siteplan/svg.ts';
  import type { SitePlanOverlay } from '../siteplan/overlays.ts';
  import type { Category, Container, SitePlanState, SpatialCoord } from '../types';

  let {
    siteplan,
    containers,
    categories,
    canEdit,
    focusContainerId = null,
    initialCategory = '',
    initialQuickFilter = 'all',
    onSyncPlan,
    onEditContainer,
    onPlaceAtSpot,
    onRemoveFromMap,
    onRequestLogin,
  }: {
    siteplan: SitePlanState;
    containers: Container[];
    categories: Category[];
    canEdit: boolean;
    focusContainerId?: string | null;
    initialCategory?: string;
    initialQuickFilter?: 'all' | 'empty' | 'audit' | 'unlabelled';
    onSyncPlan: () => Promise<void>;
    onEditContainer: (c: Container) => void;
    onPlaceAtSpot: (container: Container | null, spot: { level_id: string; x_m: number; y_m: number; suggested_segments: string[] }) => void;
    onRemoveFromMap: (c: Container) => Promise<void>;
    onRequestLogin: () => void;
  } = $props();

  const plan = $derived<SitePlan | null>(siteplan.plan);

  function containerTypeFamily(kind: string): string {
    const k = kind.trim().toLowerCase();
    if (!k) return 'Other';
    if (k.includes('ikea') && k.includes('bag')) return 'Bag';
    if (k.includes('ikea')) return 'IKEA box';
    if (k.includes('fabric')) return 'Fabric box';
    if (k.includes('asko')) return 'ASKO box';
    if (k.includes('bag') || k.includes('tote') || k.includes('sack')) return 'Bag';
    if (k.includes('section') || k.includes('shelf') || k.includes('rack')) return 'Shelf section';
    if (k.includes('drawer') || k.includes('cabinet') || k.includes('cupboard')) return 'Drawer / Cabinet';
    if (k.includes('box') || k.includes('bin') || k.includes('crate') || k.includes('case')) return 'Other box';
    return 'Other';
  }

  function loadStorageLayers() {
    const defaults = {
      showLabels: true,
      showRoomSummary: false,
      showDimensions: true,
      showZones: true,
      showOccupied: true,
      showEmpty: true,
      showAudit: true,
      showLabelled: true,
      showUnlabelled: true,
      hiddenTypes: [] as string[],
    };
    try {
      const raw = window.localStorage.getItem('storage.fp.layers');
      if (!raw) return defaults;
      const p = JSON.parse(raw);
      return {
        showLabels: typeof p.showLabels === 'boolean' ? p.showLabels : defaults.showLabels,
        showRoomSummary: typeof p.showRoomSummary === 'boolean' ? p.showRoomSummary : defaults.showRoomSummary,
        showDimensions: typeof p.showDimensions === 'boolean' ? p.showDimensions : defaults.showDimensions,
        showZones: typeof p.showZones === 'boolean' ? p.showZones : defaults.showZones,
        showOccupied: typeof p.showOccupied === 'boolean' ? p.showOccupied : defaults.showOccupied,
        showEmpty: typeof p.showEmpty === 'boolean' ? p.showEmpty : defaults.showEmpty,
        showAudit: typeof p.showAudit === 'boolean' ? p.showAudit : defaults.showAudit,
        showLabelled: typeof p.showLabelled === 'boolean' ? p.showLabelled : defaults.showLabelled,
        showUnlabelled: typeof p.showUnlabelled === 'boolean' ? p.showUnlabelled : defaults.showUnlabelled,
        hiddenTypes: Array.isArray(p.hiddenTypes) ? p.hiddenTypes.map(String) : defaults.hiddenTypes,
      };
    } catch {
      return defaults;
    }
  }

  const initLayers = loadStorageLayers();

  let scope = $state<string>('overview');
  let ordinal = $state<number>(0);
  let showDimensions = $state(initLayers.showDimensions);
  let showZones = $state(initLayers.showZones);
  let showOnionSkin = $state(false);
  let showLabels = $state(initLayers.showLabels);
  let showRoomSummary = $state(initLayers.showRoomSummary);
  let showOccupied = $state(initLayers.showOccupied);
  let showEmpty = $state(initLayers.showEmpty);
  let showAudit = $state(initLayers.showAudit);
  let showLabelled = $state(initLayers.showLabelled);
  let showUnlabelled = $state(initLayers.showUnlabelled);
  let hiddenTypes = $state<string[]>(initLayers.hiddenTypes);
  let showTypeRow = $state(false);
  let categoryFilter = $state('');
  let search = $state('');
  let syncing = $state(false);
  let selectedStackId = $state<string | null>(null);
  let placingContainer = $state<Container | null>(null);
  let drawerOpen = $state(true);

  let svgEl: SVGSVGElement | undefined = $state();
  let view = $state({ x: -1.6, y: -1.8, w: 32, h: 24 });
  let panState = $state<{ startClient: Point2D; startView: { x: number; y: number }; moved: boolean } | null>(null);

  $effect(() => {
    categoryFilter = initialCategory;
  });
  $effect(() => {
    if (initialQuickFilter === 'empty') {
      showOccupied = false; showEmpty = true; showAudit = false; showLabelled = true; showUnlabelled = true;
    } else if (initialQuickFilter === 'audit') {
      showOccupied = false; showEmpty = false; showAudit = true; showLabelled = true; showUnlabelled = true;
    } else if (initialQuickFilter === 'unlabelled') {
      showOccupied = true; showEmpty = true; showAudit = true; showLabelled = false; showUnlabelled = true;
    }
  });
  $effect(() => {
    try {
      window.localStorage.setItem('storage.fp.layers', JSON.stringify({
        showLabels,
        showRoomSummary,
        showDimensions,
        showZones,
        showOccupied,
        showEmpty,
        showAudit,
        showLabelled,
        showUnlabelled,
        hiddenTypes,
      }));
    } catch {
      // ignore storage errors
    }
  });

  const availableTypeFamilies = $derived.by(() => {
    const counts = new Map<string, number>();
    for (const c of containers) {
      const fam = containerTypeFamily(c.kind);
      counts.set(fam, (counts.get(fam) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([name, count]) => ({ name, count }));
  });

  const hasCustomVisibility = $derived(
    !showOccupied || !showEmpty || !showAudit || !showLabelled || !showUnlabelled || hiddenTypes.length > 0 || Boolean(categoryFilter) || Boolean(search.trim()),
  );

  function resetVisibility() {
    showOccupied = true;
    showEmpty = true;
    showAudit = true;
    showLabelled = true;
    showUnlabelled = true;
    hiddenTypes = [];
    categoryFilter = '';
    search = '';
  }

  function toggleTypeFamily(name: string, checked: boolean) {
    if (checked) {
      hiddenTypes = hiddenTypes.filter(t => t !== name);
    } else if (!hiddenTypes.includes(name)) {
      hiddenTypes = [...hiddenTypes, name];
    }
  }

  const buildingById = $derived(new Map<string, Building>((plan?.buildings ?? []).map(b => [b.id, b])));
  const levelById = $derived(new Map<string, Level>((plan?.levels ?? []).map(l => [l.id, l])));

  const ordinals = $derived.by(() => {
    if (!plan) return [0];
    const set = new Set<number>();
    for (const l of plan.levels) {
      if (scope === 'overview') {
        if (l.building_id) set.add(l.ordinal);
      } else if (l.building_id === scope) {
        set.add(l.ordinal);
      }
    }
    return set.size ? [...set].sort((a, b) => b - a) : [0];
  });

  const activeLevel = $derived.by(() => {
    if (!plan || scope === 'overview') return null;
    const lvls = plan.levels.filter(l => l.building_id === scope).sort((a, b) => a.ordinal - b.ordinal);
    return lvls.find(l => l.ordinal === ordinal) ?? lvls[0] ?? null;
  });

  function fitView() {
    if (!plan) return;
    if (scope === 'overview') {
      view = { x: -1.6, y: -1.8, w: plan.site.width_m + 3.2, h: plan.site.height_m + 3.4 };
    } else {
      const b = buildingById.get(scope);
      if (!b) return;
      const lvl = activeLevel;
      const poly = (lvl ? effectiveLevelFootprint(lvl, b) : null) ?? b.footprint;
      const xs = poly.map(p => p[0]);
      const ys = poly.map(p => p[1]);
      const minX = Math.min(...xs);
      const maxX = Math.max(...xs);
      const minY = Math.min(...ys);
      const maxY = Math.max(...ys);
      view = { x: minX - 1.4, y: minY - 1.4, w: Math.max(6, maxX - minX + 2.8), h: Math.max(5, maxY - minY + 2.8) };
    }
  }

  $effect(() => {
    if (!plan) return;
    void scope;
    void ordinal;
    if (ordinals.length && !ordinals.includes(ordinal)) {
      ordinal = ordinals.includes(0) ? 0 : ordinals[0];
      return;
    }
    fitView();
  });

  $effect(() => {
    if (!focusContainerId || !plan) return;
    const target = containers.find(c => c.id === focusContainerId);
    if (!target?.spatial) return;
    const lvl = levelById.get(target.spatial.level_id);
    if (!lvl) return;
    scope = lvl.building_id ?? 'overview';
    ordinal = lvl.ordinal;
    selectedStackId = target.id;
  });

  const matchingContainers = $derived.by(() => {
    const q = search.trim().toLowerCase();
    const hiddenSet = new Set(hiddenTypes);
    return containers.filter(c => {
      if (categoryFilter && !c.categories.some(cat => cat.toLowerCase() === categoryFilter.toLowerCase())) return false;
      if (c.status === 'occupied' && !showOccupied) return false;
      if (c.status === 'empty' && !showEmpty) return false;
      if ((c.status === 'unknown' || c.status === 'unrecorded') && !showAudit) return false;
      if (c.labelled && !showLabelled) return false;
      if (!c.labelled && !showUnlabelled) return false;
      if (hiddenSet.size && hiddenSet.has(containerTypeFamily(c.kind))) return false;
      if (q) {
        const hay = [c.kind, c.label, c.notes, c.location_path, ...c.categories, ...Object.values(c.attrs)].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  });

  const unplacedContainers = $derived(matchingContainers.filter(c => !c.spatial));

  const placedOnView = $derived.by(() => {
    if (!plan) return [] as Array<{ item: PlacedItem; container: Container }>;
    const out: Array<{ item: PlacedItem; container: Container }> = [];
    for (const c of matchingContainers) {
      const sp = c.spatial;
      if (!sp) continue;
      const lvl = levelById.get(sp.level_id);
      if (!lvl) continue;
      let rx = sp.x_m;
      let ry = sp.y_m;
      if (scope === 'overview') {
        if (lvl.building_id) {
          if (lvl.ordinal !== ordinal) continue;
          const b = buildingById.get(lvl.building_id);
          if (!b) continue;
          const pt = localToSite([sp.x_m, sp.y_m], b);
          rx = pt[0];
          ry = pt[1];
        }
      } else {
        if (!activeLevel || sp.level_id !== activeLevel.id) continue;
      }
      out.push({
        container: c,
        item: {
          id: c.id,
          label: c.label || c.kind,
          kind: c.status,
          role: c.status,
          status: c.status === 'empty' ? 'up' : 'unknown',
          level_id: scope === 'overview' ? 'overview' : sp.level_id,
          x_m: rx,
          y_m: ry,
          z_m: sp.z_m ?? null,
          mount: sp.mount ?? null,
          attrs: c.attrs,
          location_path: c.location_path,
          location_segments: c.location_segments,
        },
      });
    }
    return out;
  });

  const stacks = $derived.by(() => {
    const byId = new Map(placedOnView.map(e => [e.container.id, e.container]));
    const raw = clusterPlacedItems(placedOnView.map(e => e.item), scope === 'overview' ? 0.9 : 0.45);
    return raw.map(cl => ({
      id: cl.id,
      x_m: cl.x_m,
      y_m: cl.y_m,
      containers: cl.items.map(it => byId.get(it.id)!).filter(Boolean),
    }));
  });

  const selectedStack = $derived.by(() => {
    if (!selectedStackId) return null;
    return stacks.find(s => s.id === selectedStackId || s.containers.some(c => c.id === selectedStackId)) ?? null;
  });

  const activeOverlays = $derived.by((): SitePlanOverlay[] => {
    if (!plan || !showRoomSummary) return [];
    const perZone = new Map<string, { total: number; empty: number; audit: number }>();
    for (const c of matchingContainers) {
      const sp = c.spatial;
      if (!sp) continue;
      const hits = resolveOverlappingZones(plan, sp.level_id, sp.x_m, sp.y_m);
      const primary = hits[0];
      if (!primary) continue;
      const cur = perZone.get(primary.zoneId) ?? { total: 0, empty: 0, audit: 0 };
      cur.total += 1;
      if (c.status === 'empty') cur.empty += 1;
      if (c.status === 'unknown' || c.status === 'unrecorded') cur.audit += 1;
      perZone.set(primary.zoneId, cur);
    }
    const overlays: SitePlanOverlay[] = [];
    for (const [zoneId, st] of perZone) {
      const hasEmpty = st.empty > 0;
      const tintFill = hasEmpty ? '#dcfce7' : st.audit === st.total ? '#fef3c7' : '#e0f2fe';
      const badgeColor = hasEmpty ? '#15803d' : st.audit === st.total ? '#b45309' : '#0f766e';
      const label = hasEmpty
        ? `${st.total} box${st.total === 1 ? '' : 'es'} · ${st.empty} empty`
        : `${st.total} box${st.total === 1 ? '' : 'es'}`;
      overlays.push({ kind: 'zone_tint', zone_id: zoneId, fill: tintFill, opacity: 0.72 });
      overlays.push({
        kind: 'zone_badge',
        id: `room-boxes-${zoneId}`,
        zone_id: zoneId,
        icon: 'box',
        label,
        color: badgeColor,
        bg: '#ffffff',
      });
    }
    return overlays;
  });

  const baseSvg = $derived.by(() => {
    if (!plan) return '';
    return renderArchitecturalBaseSvg(plan, {
      defsPrefix: 'st',
      scope,
      ordinal,
      levelId: scope === 'overview' ? null : activeLevel?.id ?? null,
      showDimensions,
      showZones,
      showOnionSkin,
      overlays: activeOverlays,
    });
  });

  function clientToSvg(clientX: number, clientY: number): Point2D | null {
    if (!svgEl) return null;
    const rect = svgEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const scale = Math.max(view.w / rect.width, view.h / rect.height);
    const rw = view.w / scale;
    const rh = view.h / scale;
    return [
      view.x + (clientX - rect.left - (rect.width - rw) / 2) * scale,
      view.y + (clientY - rect.top - (rect.height - rh) / 2) * scale,
    ];
  }

  function resolveSpot(svgPt: Point2D): { level_id: string; x_m: number; y_m: number; suggested_segments: string[] } | null {
    if (!plan) return null;
    if (scope !== 'overview' && activeLevel) {
      const zones = resolveOverlappingZones(plan, activeLevel.id, svgPt[0], svgPt[1]);
      return {
        level_id: activeLevel.id,
        x_m: Math.round(svgPt[0] * 100) / 100,
        y_m: Math.round(svgPt[1] * 100) / 100,
        suggested_segments: zones[0]?.segments ?? activeLevel.path_prefix,
      };
    }
    for (const b of plan.buildings) {
      const local = siteToLocal(svgPt, b);
      const lvl = plan.levels.find(l => l.building_id === b.id && l.ordinal === ordinal) ?? plan.levels.find(l => l.building_id === b.id);
      const fp = (lvl ? effectiveLevelFootprint(lvl, b) : null) ?? b.footprint;
      if (lvl && pointInPolygon(local, fp)) {
        const zones = resolveOverlappingZones(plan, lvl.id, local[0], local[1]);
        return {
          level_id: lvl.id,
          x_m: Math.round(local[0] * 100) / 100,
          y_m: Math.round(local[1] * 100) / 100,
          suggested_segments: zones[0]?.segments ?? lvl.path_prefix,
        };
      }
    }
    const outdoor = plan.levels.find(l => !l.building_id);
    if (outdoor) {
      const zones = resolveOverlappingZones(plan, outdoor.id, svgPt[0], svgPt[1]);
      return {
        level_id: outdoor.id,
        x_m: Math.round(svgPt[0] * 100) / 100,
        y_m: Math.round(svgPt[1] * 100) / 100,
        suggested_segments: zones[0]?.segments ?? outdoor.path_prefix,
      };
    }
    return null;
  }

  function chooseToPlace(c: Container) {
    if (!canEdit) {
      onRequestLogin();
      return;
    }
    selectedStackId = null;
    placingContainer = placingContainer?.id === c.id ? null : c;
  }

  function handleCanvasClick(event: MouseEvent) {
    if (panState?.moved) return;
    const target = event.target as Element | null;
    if (placingContainer && canEdit) {
      const pt = clientToSvg(event.clientX, event.clientY);
      if (pt) {
        const spot = resolveSpot(pt);
        if (spot) {
          const box = placingContainer;
          placingContainer = null;
          onPlaceAtSpot(box, spot);
        }
      }
      return;
    }
    if (target?.closest('[data-storage-pin]')) return;
    const openEl = target?.closest('[data-open-building]');
    if (openEl) {
      const bid = openEl.getAttribute('data-open-building');
      if (bid) {
        scope = bid;
        selectedStackId = null;
      }
      return;
    }
    selectedStackId = null;
  }

  function handleWheel(event: WheelEvent) {
    event.preventDefault();
    const pt = clientToSvg(event.clientX, event.clientY);
    if (!pt) return;
    const factor = event.deltaY > 0 ? 1.15 : 0.87;
    const nw = Math.max(2, Math.min(120, view.w * factor));
    const nh = (view.h / view.w) * nw;
    const rx = (pt[0] - view.x) / view.w;
    const ry = (pt[1] - view.y) / view.h;
    view = { x: pt[0] - rx * nw, y: pt[1] - ry * nh, w: nw, h: nh };
  }

  function zoomBy(factor: number) {
    const cx = view.x + view.w / 2;
    const cy = view.y + view.h / 2;
    const nw = Math.max(2, Math.min(120, view.w * factor));
    const nh = (view.h / view.w) * nw;
    view = { x: cx - nw / 2, y: cy - nh / 2, w: nw, h: nh };
  }

  function stackColor(items: Container[]): string {
    if (categoryFilter) return '#4f46e5';
    if (items.some(c => c.status === 'empty')) return '#15803d';
    if (items.every(c => c.status === 'unknown' || c.status === 'unrecorded')) return '#b45309';
    return '#0f766e';
  }

  function stackPillLabel(items: Container[]): string {
    if (items.length === 1) {
      const c = items[0];
      if (c.status === 'empty') return `EMPTY · ${c.kind.slice(0, 14)}`;
      if (c.categories.length) return c.categories.slice(0, 2).join(', ').slice(0, 24);
      return `${c.status.toUpperCase()} · ${c.kind.slice(0, 12)}`;
    }
    const emptyCnt = items.filter(c => c.status === 'empty').length;
    if (showEmpty && !showOccupied && !showAudit) return `${emptyCnt} empty`;
    return `${items.length} containers`;
  }

  async function doSync() {
    syncing = true;
    try {
      await onSyncPlan();
    } finally {
      syncing = false;
    }
  }
</script>

{#if !plan}
  <section class="card empty-panel">
    <h3>No floor plan synced yet</h3>
    <p class="muted">
      Configure <code>STORAGE_SITEPLAN_URL</code> to pull your property map from Siteplan Studio.
    </p>
    {#if canEdit && siteplan.upstream_configured}
      <button type="button" class="primary" disabled={syncing} onclick={doSync}>
        {syncing ? 'Syncing…' : 'Sync map from Siteplan'}
      </button>
    {/if}
  </section>
{:else}
  <div class="fp-shell">
    <!-- Filter & Scope Bar -->
    <div class="card fp-bar">
      <div class="fp-bar-row">
        <div class="pill-group" role="tablist" aria-label="Building scope">
          <button type="button" class="pill" class:active={scope === 'overview'} onclick={() => { scope = 'overview'; selectedStackId = null; }}>
            Overview
          </button>
          {#each plan.buildings as b (b.id)}
            <button type="button" class="pill" class:active={scope === b.id} onclick={() => { scope = b.id; selectedStackId = null; }}>
              {b.name}
            </button>
          {/each}
        </div>

        <div class="pill-group" role="tablist" aria-label="Floor level">
          {#each ordinals as ord (ord)}
            <button type="button" class="pill" class:active={ordinal === ord} onclick={() => { ordinal = ord; selectedStackId = null; }}>
              {floorLabel(ord)}
            </button>
          {/each}
        </div>

        <div class="fp-actions">
          {#if canEdit && siteplan.upstream_configured}
            <button type="button" class="light btn-sm" disabled={syncing} onclick={doSync}>
              {syncing ? 'Syncing…' : 'Sync map'}
            </button>
          {/if}
          {#if siteplan.editor_url}
            <a class="light btn-sm link-btn" href={siteplan.editor_url} target="_blank" rel="noopener noreferrer">
              Edit map ↗
            </a>
          {/if}
          <button type="button" class="light btn-sm" onclick={() => { drawerOpen = !drawerOpen; }}>
            {drawerOpen ? 'Hide list' : 'Show list'}
          </button>
        </div>
      </div>

      <div class="fp-bar-row">
        <input class="search-sm" type="search" placeholder="Filter boxes, categories, notes…" bind:value={search} />
        <select bind:value={categoryFilter} aria-label="Spotlight category">
          <option value="">All categories</option>
          {#each categories as cat (cat.id)}
            <option value={cat.name}>{cat.name} ({cat.container_count})</option>
          {/each}
        </select>

        <div class="fp-toggles" role="group" aria-label="Container visibility">
          <label><input type="checkbox" bind:checked={showOccupied} /> Occupied</label>
          <label><input type="checkbox" bind:checked={showEmpty} /> Empty</label>
          <label><input type="checkbox" bind:checked={showAudit} /> Needs audit</label>
          <span class="fp-sep" aria-hidden="true">|</span>
          <label><input type="checkbox" bind:checked={showLabelled} /> [x] Labelled</label>
          <label><input type="checkbox" bind:checked={showUnlabelled} /> [ ] Unlabelled</label>
          {#if availableTypeFamilies.length > 1}
            <button type="button" class={showTypeRow || hiddenTypes.length ? 'pill active' : 'pill'} onclick={() => { showTypeRow = !showTypeRow; }}>
              Box types{hiddenTypes.length ? ` (${availableTypeFamilies.length - hiddenTypes.length}/${availableTypeFamilies.length})` : ''}
            </button>
          {/if}
          {#if hasCustomVisibility}
            <button type="button" class="quiet" onclick={resetVisibility}>Reset</button>
          {/if}
        </div>

        <div class="fp-toggles" role="group" aria-label="Floor plan overlays">
          <label><input type="checkbox" bind:checked={showLabels} /> Box labels</label>
          <label><input type="checkbox" bind:checked={showRoomSummary} /> Room summary</label>
          <label><input type="checkbox" bind:checked={showZones} /> Zones</label>
          <label><input type="checkbox" bind:checked={showDimensions} /> Dims</label>
          <label><input type="checkbox" bind:checked={showOnionSkin} /> Below</label>
        </div>
      </div>

      {#if showTypeRow && availableTypeFamilies.length > 1}
        <div class="fp-bar-row fp-types-row" role="group" aria-label="Container types">
          <span class="small muted strong">Container types:</span>
          {#each availableTypeFamilies as fam (fam.name)}
            <label class="fp-type-check">
              <input
                type="checkbox"
                checked={!hiddenTypes.includes(fam.name)}
                onchange={e => toggleTypeFamily(fam.name, e.currentTarget.checked)}
              />
              {fam.name} <span class="muted">({fam.count})</span>
            </label>
          {/each}
        </div>
      {/if}
    </div>

    {#if siteplan.stale}
      <div class="banner warn">Showing cached floor plan (Siteplan unreachable: {siteplan.error})</div>
    {/if}

    {#if placingContainer}
      <div class="banner info">
        <span>Click anywhere on the floor plan to place <strong>{placingContainer.label || placingContainer.kind}</strong></span>
        <button type="button" class="light btn-sm" onclick={() => { placingContainer = null; }}>Cancel</button>
      </div>
    {/if}

    <div class="fp-workspace" class:full={!drawerOpen}>
      <div class="card fp-stage">
        <!-- svelte-ignore a11y_click_events_have_key_events -->
        <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
        <svg
          bind:this={svgEl}
          class="fp-svg"
          class:placing={Boolean(placingContainer)}
          viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
          role="application"
          aria-label="Storage floor plan"
          onwheel={handleWheel}
          onclick={handleCanvasClick}
          onpointerdown={e => {
            if (e.button !== 0 || placingContainer) return;
            if ((e.target as Element | null)?.closest('[data-storage-pin],[data-open-building]')) return;
            panState = { startClient: [e.clientX, e.clientY], startView: { x: view.x, y: view.y }, moved: false };
            (e.currentTarget as Element).setPointerCapture(e.pointerId);
          }}
          onpointermove={e => {
            if (!panState || !svgEl) return;
            const dx = e.clientX - panState.startClient[0];
            const dy = e.clientY - panState.startClient[1];
            if (Math.hypot(dx, dy) > 4) panState.moved = true;
            const rect = svgEl.getBoundingClientRect();
            const scale = Math.max(view.w / rect.width, view.h / rect.height);
            view = { ...view, x: panState.startView.x - dx * scale, y: panState.startView.y - dy * scale };
          }}
          onpointerup={() => { panState = null; }}
        >
          <defs>{@html renderArchitecturalDefs('st')}</defs>
          <rect x={view.x - 40} y={view.y - 40} width={view.w + 80} height={view.h + 80} fill="#f9f9f5" />
          <rect x={-10} y={-10} width={plan.site.width_m + 30} height={plan.site.height_m + 30} fill="url(#st-grid-lg)" />
          {@html baseSvg}

          <!-- Storage container pins -->
          {#each stacks as st (st.id)}
            {@const r = scope === 'overview' ? 0.38 : 0.28}
            {@const color = stackColor(st.containers)}
            {@const isSel = selectedStack?.id === st.id}
            {@const txt = stackPillLabel(st.containers)}
            {@const fs = scope === 'overview' ? 0.34 : 0.24}
            {@const pw = Math.max(1.3, txt.length * fs * 0.56 + 0.45)}
            {@const ph = fs * 1.65}
            <g
              data-storage-pin={st.id}
              class="fp-pin"
              transform={`translate(${st.x_m} ${st.y_m})`}
              role="button"
              tabindex="0"
              aria-label={txt}
              onclick={e => {
                e.stopPropagation();
                if (placingContainer && canEdit && st.containers[0]?.spatial) {
                  const sp = st.containers[0].spatial as SpatialCoord;
                  const box = placingContainer;
                  placingContainer = null;
                  onPlaceAtSpot(box, {
                    level_id: sp.level_id,
                    x_m: sp.x_m,
                    y_m: sp.y_m,
                    suggested_segments: st.containers[0].location_segments,
                  });
                  return;
                }
                selectedStackId = st.id;
              }}
              onkeydown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectedStackId = st.id; } }}
            >
              {#if isSel || categoryFilter}
                <circle cx="0" cy="0" r={r * 1.7} fill={color} opacity="0.22" />
              {/if}
              <circle cx="0" cy="0" r={r} fill={color} stroke={isSel ? '#111827' : '#ffffff'} stroke-width={r * 0.28} filter="url(#st-pin-shadow)" />
              <text x="0" y={r * 0.06} text-anchor="middle" dominant-baseline="middle" font-size={r * 0.96} font-weight="700" fill="#ffffff">
                {st.containers.length > 1 ? st.containers.length : (st.containers[0].status === 'empty' ? 'E' : 'B')}
              </text>
              {#if showLabels || isSel}
                <g pointer-events="none">
                  <rect x={-pw / 2} y={r + 0.12} width={pw} height={ph} rx={ph / 2} fill="#ffffff" fill-opacity="0.95" stroke={isSel ? '#111827' : '#cbd5e1'} stroke-width="0.04" />
                  <text x="0" y={r + 0.12 + ph * 0.68} text-anchor="middle" font-size={fs} font-weight="600" fill="#1e293b">
                    {txt}
                  </text>
                </g>
              {/if}
            </g>
          {/each}
        </svg>

        <div class="fp-zoom">
          <button type="button" class="light btn-sm" aria-label="Zoom in" onclick={() => zoomBy(0.8)}>+</button>
          <button type="button" class="light btn-sm" aria-label="Zoom out" onclick={() => zoomBy(1.25)}>−</button>
          <button type="button" class="light btn-sm" onclick={fitView}>Fit</button>
        </div>

        {#if selectedStack}
          <aside class="card fp-popover">
            <div class="pop-head">
              <div>
                <strong>{selectedStack.containers.length === 1 ? (selectedStack.containers[0].label || selectedStack.containers[0].kind) : `${selectedStack.containers.length} co-located containers`}</strong>
                <div class="muted small">{selectedStack.containers[0].location_path || 'No path'}</div>
              </div>
              <button type="button" class="quiet" onclick={() => { selectedStackId = null; }}>Close</button>
            </div>
            <div class="pop-list">
              {#each selectedStack.containers as box (box.id)}
                <div class="pop-item">
                  <div class="pop-item-top">
                    <strong>{box.label ? `${box.label} (${box.kind})` : box.kind}</strong>
                    <span class="status-tag {box.status}">{box.status}</span>
                  </div>
                  <div class="chips">
                    <span class="chip">{box.labelled ? '[x] Labelled' : '[ ] Unlabelled'}</span>
                    {#if box.spatial?.z_m != null}<span class="chip">z={box.spatial.z_m}m</span>{/if}
                    {#if box.spatial?.mount}<span class="chip">{box.spatial.mount}</span>{/if}
                    {#each Object.entries(box.attrs) as [k, v]}
                      <span class="chip">{k}: {v}</span>
                    {/each}
                  </div>
                  {#if box.categories.length}
                    <div class="chips">
                      {#each box.categories as cat}
                        <span class="cat-chip">{cat}</span>
                      {/each}
                    </div>
                  {/if}
                  {#if box.notes}<p class="small muted">{box.notes}</p>{/if}
                  {#if canEdit}
                    <div class="pop-actions">
                      <button type="button" class="light btn-xs" onclick={() => onEditContainer(box)}>Edit</button>
                      <button type="button" class="light btn-xs" onclick={() => { selectedStackId = null; placingContainer = box; }}>Move pin</button>
                      <button type="button" class="quiet" onclick={() => onRemoveFromMap(box)}>Unplace</button>
                    </div>
                  {/if}
                </div>
              {/each}
            </div>
            {#if canEdit && selectedStack.containers[0].spatial}
              {@const sp = selectedStack.containers[0].spatial as SpatialCoord}
              <button
                type="button"
                class="light btn-sm"
                onclick={() => onPlaceAtSpot(null, {
                  level_id: sp.level_id,
                  x_m: sp.x_m,
                  y_m: sp.y_m,
                  suggested_segments: selectedStack.containers[0].location_segments,
                })}
              >
                + Add another container here
              </button>
            {/if}
          </aside>
        {/if}
      </div>

      {#if drawerOpen}
        <aside class="card fp-drawer">
          <section>
            <h4>On this view ({placedOnView.length})</h4>
            {#if placedOnView.length === 0}
              <p class="small muted">No matching containers placed on this floor.</p>
            {:else}
              <ul class="drawer-list">
                {#each placedOnView as { container: c } (c.id)}
                  <li>
                    <button
                      type="button"
                      class="drawer-row"
                      class:active={selectedStack?.containers.some(x => x.id === c.id)}
                      onclick={() => { selectedStackId = c.id; }}
                    >
                      <span>{c.categories[0] || c.status.toUpperCase()} <small class="muted">· {c.kind}</small></span>
                      <span class="status-dot {c.status}"></span>
                    </button>
                  </li>
                {/each}
              </ul>
            {/if}
          </section>

          <section>
            <h4>Unplaced ({unplacedContainers.length})</h4>
            {#if !canEdit && unplacedContainers.length > 0}
              <div class="drawer-signin-hint">
                <span class="small muted">Sign in to place containers on the floor plan.</span>
                <button type="button" class="primary btn-xs" onclick={onRequestLogin}>Sign in</button>
              </div>
            {/if}
            {#if unplacedContainers.length === 0}
              <p class="small muted">All matching containers are placed on the map.</p>
            {:else}
              <ul class="drawer-list">
                {#each unplacedContainers as c (c.id)}
                  {@const isPlacing = placingContainer?.id === c.id}
                  <li class="unplaced-item" class:active={isPlacing}>
                    <button
                      type="button"
                      class="unplaced-main"
                      onclick={() => chooseToPlace(c)}
                      title={canEdit ? 'Click to choose, then click on the floor plan to place' : 'Sign in to place this container on the floor plan'}
                    >
                      <div class="small strong">{c.categories.join(', ') || c.status.toUpperCase()}</div>
                      <div class="small muted">{c.kind} · {c.location_path || 'No area'}</div>
                    </button>
                    {#if canEdit}
                      <button
                        type="button"
                        class={isPlacing ? 'primary btn-xs' : 'light btn-xs'}
                        onclick={() => chooseToPlace(c)}
                      >
                        {isPlacing ? 'Placing…' : 'Place'}
                      </button>
                    {/if}
                  </li>
                {/each}
              </ul>
            {/if}
          </section>
        </aside>
      {/if}
    </div>
  </div>
{/if}
