<script lang="ts">
  import { onMount } from 'svelte';
  import { deriveHeightBand, HEIGHT_BANDS, type MountKind } from './siteplan/schema.ts';
  import StorageFloorPlan from './components/StorageFloorPlan.svelte';
  import type { Category, Container, ContainerStatus, SpatialCoord, StorageSnapshot } from './types';

  const MOUNTS: MountKind[] = ['floor', 'shelf', 'rack', 'wall', 'ceiling', 'desk', 'outdoor'];
  const STATUSES: ContainerStatus[] = ['occupied', 'empty', 'unknown', 'unrecorded'];

  let snapshot = $state<StorageSnapshot | null>(null);
  let loading = $state(true);
  let error = $state('');
  let notice = $state('');

  // Auth modal
  let showLogin = $state(false);
  let token = $state('');
  let loginError = $state('');
  let busy = $state(false);

  // Navigation & find filters
  let tab = $state<'containers' | 'floorplan' | 'categories'>('containers');
  let search = $state('');
  let quickFilter = $state<'all' | 'empty' | 'audit' | 'unlabelled' | 'unplaced'>('all');
  let categoryFilter = $state('');
  let areaFilter = $state('');
  let focusContainerId = $state<string | null>(null);
  let fpInitialCategory = $state('');
  let fpInitialQuick = $state<'all' | 'empty' | 'audit' | 'unlabelled'>('all');

  // Container add/edit modal
  let editModal = $state<{
    id: string | null;
    kind: string;
    label: string;
    labelled: boolean;
    status: ContainerStatus;
    categories: string[];
    newCategoryInput: string;
    notes: string;
    locationPath: string;
    spatial: SpatialCoord | null;
    zInput: string;
    mount: MountKind | '';
    height: string;
    extraAttrs: Array<{ key: string; value: string }>;
  } | null>(null);
  let modalError = $state('');

  // Category management state
  let catSearch = $state('');
  let newCatName = $state('');
  let mergeSource = $state<Category | null>(null);
  let mergeTargetId = $state<number>(0);

  const canEdit = $derived(Boolean(snapshot?.viewer.can_edit));
  const containers = $derived(snapshot?.containers ?? []);
  const categories = $derived(snapshot?.categories ?? []);

  async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    const headers: Record<string, string> = {};
    if (method !== 'GET') headers['X-Storage-Write'] = '1';
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch('/api/v1' + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!res.ok) {
      const payload = await res.json().catch(() => null);
      throw new Error(typeof payload?.detail === 'string' ? payload.detail : res.statusText);
    }
    return res.json();
  }

  async function loadSnapshot() {
    error = '';
    try {
      snapshot = await api<StorageSnapshot>('/snapshot');
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to load storage inventory';
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    void loadSnapshot();
  });

  function flash(msg: string) {
    notice = msg;
    setTimeout(() => { if (notice === msg) notice = ''; }, 3500);
  }

  // Known container kinds & areas for autocomplete & sidebar
  const knownKinds = $derived([...new Set(containers.map(c => c.kind).filter(Boolean))].sort());
  const areaCounts = $derived.by(() => {
    const map = new Map<string, number>();
    for (const c of containers) {
      const key = c.location_path || 'Unassigned';
      map.set(key, (map.get(key) ?? 0) + 1);
    }
    return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  });

  const filteredContainers = $derived.by(() => {
    const q = search.trim().toLowerCase();
    return containers.filter(c => {
      if (categoryFilter && !c.categories.some(x => x.toLowerCase() === categoryFilter.toLowerCase())) return false;
      if (areaFilter) {
        const key = c.location_path || 'Unassigned';
        if (key !== areaFilter && !key.startsWith(areaFilter + '.')) return false;
      }
      if (quickFilter === 'empty' && c.status !== 'empty') return false;
      if (quickFilter === 'audit' && c.status !== 'unknown' && c.status !== 'unrecorded') return false;
      if (quickFilter === 'unlabelled' && c.labelled) return false;
      if (quickFilter === 'unplaced' && c.spatial !== null) return false;
      if (q) {
        const hay = [c.kind, c.label, c.notes, c.location_path, c.status, ...c.categories, ...Object.entries(c.attrs).flat()].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  });

  const filteredCategories = $derived.by(() => {
    const q = catSearch.trim().toLowerCase();
    return categories.filter(c => !q || c.name.toLowerCase().includes(q) || c.description.toLowerCase().includes(q));
  });

  function openNewContainer(prefill?: { location_segments?: string[]; spatial?: SpatialCoord | null }) {
    modalError = '';
    editModal = {
      id: null,
      kind: 'Medium IKEA box',
      label: '',
      labelled: false,
      status: 'occupied',
      categories: [],
      newCategoryInput: '',
      notes: '',
      locationPath: (prefill?.location_segments ?? (areaFilter && areaFilter !== 'Unassigned' ? areaFilter.split('.') : [])).join('.'),
      spatial: prefill?.spatial ?? null,
      zInput: prefill?.spatial?.z_m != null ? String(prefill.spatial.z_m) : '',
      mount: prefill?.spatial?.mount ?? '',
      height: '',
      extraAttrs: [],
    };
  }

  function openEditContainer(c: Container, overrideSpot?: { level_id: string; x_m: number; y_m: number; suggested_segments: string[] }) {
    modalError = '';
    const sp = overrideSpot
      ? { level_id: overrideSpot.level_id, x_m: overrideSpot.x_m, y_m: overrideSpot.y_m, z_m: c.spatial?.z_m ?? null, mount: c.spatial?.mount ?? null }
      : c.spatial;
    const locSegs = overrideSpot && overrideSpot.suggested_segments.length
      ? overrideSpot.suggested_segments
      : c.location_segments;
    const extraAttrs = Object.entries(c.attrs)
      .filter(([k]) => k !== 'height')
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([key, value]) => ({ key, value }));
    editModal = {
      id: c.id,
      kind: c.kind,
      label: c.label,
      labelled: c.labelled,
      status: c.status,
      categories: [...c.categories],
      newCategoryInput: '',
      notes: c.notes,
      locationPath: locSegs.join('.'),
      spatial: sp,
      zInput: sp?.z_m != null ? String(sp.z_m) : '',
      mount: sp?.mount ?? '',
      height: c.attrs.height ?? '',
      extraAttrs,
    };
  }

  function addCategoryChip() {
    if (!editModal) return;
    const raw = editModal.newCategoryInput.trim();
    if (!raw) return;
    if (!editModal.categories.some(c => c.toLowerCase() === raw.toLowerCase())) {
      editModal.categories = [...editModal.categories, raw];
      editModal.status = 'occupied';
    }
    editModal.newCategoryInput = '';
  }

  async function saveContainerModal(event: SubmitEvent) {
    event.preventDefault();
    if (!editModal || busy) return;
    modalError = '';
    busy = true;
    try {
      const segs = editModal.locationPath.split('.').map(s => s.trim()).filter(Boolean);
      const attrs: Record<string, string> = {};
      if (editModal.height.trim()) attrs.height = editModal.height.trim();
      for (const row of editModal.extraAttrs) {
        if (row.key.trim() && row.value.trim()) attrs[row.key.trim()] = row.value.trim();
      }
      let spatial: SpatialCoord | null = editModal.spatial;
      if (spatial) {
        const zVal = editModal.zInput.trim() === '' ? null : Number(editModal.zInput);
        if (zVal !== null && !Number.isFinite(zVal)) throw new Error('z_m must be a valid number');
        spatial = { ...spatial, z_m: zVal, mount: editModal.mount || null };
      }
      const cats = editModal.status === 'occupied' ? editModal.categories : [];
      if (editModal.id) {
        await api(`/containers/${encodeURIComponent(editModal.id)}`, 'PATCH', {
          kind: editModal.kind,
          label: editModal.label,
          labelled: editModal.labelled,
          status: editModal.status,
          categories: cats,
          notes: editModal.notes,
          location_segments: segs,
          spatial,
          clear_spatial: spatial === null,
          attrs,
        });
        flash('Container updated.');
      } else {
        await api('/containers', 'POST', {
          kind: editModal.kind,
          label: editModal.label,
          labelled: editModal.labelled,
          status: editModal.status,
          categories: cats,
          notes: editModal.notes,
          location_segments: segs,
          spatial,
          attrs,
        });
        flash('Container added.');
      }
      editModal = null;
      await loadSnapshot();
    } catch (err) {
      modalError = err instanceof Error ? err.message : 'Failed to save container';
    } finally {
      busy = false;
    }
  }

  async function toggleLabelled(c: Container) {
    if (!canEdit) return;
    try {
      await api(`/containers/${encodeURIComponent(c.id)}`, 'PATCH', { labelled: !c.labelled });
      await loadSnapshot();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Update failed';
    }
  }

  async function deleteContainer(c: Container) {
    if (!confirm(`Delete "${c.label || c.kind}"?`)) return;
    try {
      await api(`/containers/${encodeURIComponent(c.id)}`, 'DELETE');
      editModal = null;
      flash('Container removed.');
      await loadSnapshot();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Delete failed';
    }
  }

  async function removeFromMap(c: Container) {
    try {
      await api(`/containers/${encodeURIComponent(c.id)}`, 'PATCH', { clear_spatial: true });
      flash('Removed from floor plan.');
      await loadSnapshot();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Unplace failed';
    }
  }

  async function syncSitePlan() {
    await api('/siteplan/sync', 'POST');
    flash('Synced floor plan from Siteplan Studio.');
    await loadSnapshot();
  }

  async function addCategory(event: SubmitEvent) {
    event.preventDefault();
    if (!newCatName.trim()) return;
    try {
      await api('/categories', 'POST', { name: newCatName.trim() });
      newCatName = '';
      flash('Category added.');
      await loadSnapshot();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to add category';
    }
  }

  async function renameCategory(cat: Category) {
    const next = prompt(`Rename category "${cat.name}" to:`, cat.name);
    if (!next || next.trim() === cat.name) return;
    try {
      await api(`/categories/${cat.id}`, 'PATCH', { name: next.trim() });
      flash(`Renamed to ${next.trim()}.`);
      await loadSnapshot();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Rename failed';
    }
  }

  async function confirmMerge(event: SubmitEvent) {
    event.preventDefault();
    if (!mergeSource || !mergeTargetId) return;
    try {
      await api(`/categories/${mergeSource.id}/merge`, 'POST', { target_id: mergeTargetId });
      mergeSource = null;
      flash('Categories merged.');
      await loadSnapshot();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Merge failed';
    }
  }

  async function signIn(event: SubmitEvent) {
    event.preventDefault();
    busy = true;
    loginError = '';
    try {
      await api('/session', 'POST', { token });
      token = '';
      showLogin = false;
      await loadSnapshot();
      flash('Signed in as admin.');
    } catch (err) {
      loginError = err instanceof Error ? err.message : 'Invalid token';
    } finally {
      busy = false;
    }
  }

  async function signOut() {
    await api('/session', 'DELETE');
    await loadSnapshot();
    flash('Signed out.');
  }
</script>

<div class="app-shell">
  <header class="topbar">
    <div class="brand">
      <span class="brand-mark">S</span>
      <div>
        <h1>Storage</h1>
        <small class="muted">Household containers & locations</small>
      </div>
    </div>

    <nav class="tabs" aria-label="Primary navigation">
      <button type="button" class:active={tab === 'containers'} onclick={() => { tab = 'containers'; }}>
        Containers {#if snapshot}<span class="count">{snapshot.stats.total_containers}</span>{/if}
      </button>
      <button type="button" class:active={tab === 'floorplan'} onclick={() => { tab = 'floorplan'; }}>
        Floor plan {#if snapshot}<span class="count">{snapshot.stats.placed}</span>{/if}
      </button>
      <button type="button" class:active={tab === 'categories'} onclick={() => { tab = 'categories'; }}>
        Categories {#if snapshot}<span class="count">{snapshot.stats.categories}</span>{/if}
      </button>
    </nav>

    <div class="top-actions">
      {#if canEdit}
        <button type="button" class="primary btn-sm" onclick={() => openNewContainer()}>+ Add container</button>
        {#if snapshot?.viewer.auth_required}
          <button type="button" class="light btn-sm" onclick={signOut}>Sign out</button>
        {/if}
      {:else if snapshot?.viewer.auth_required}
        <button type="button" class="light btn-sm" onclick={() => { showLogin = true; }}>Sign in to edit</button>
      {/if}
    </div>
  </header>

  <main class="main">
    {#if error}<div class="banner err" role="alert">{error}</div>{/if}
    {#if notice}<div class="banner ok" role="status">{notice}</div>{/if}

    {#if loading}
      <div class="card empty-panel">Loading storage inventory…</div>
    {:else if snapshot}
      <!-- Stats strip -->
      <section class="stats-strip">
        <button type="button" class="stat-card" onclick={() => { tab = 'containers'; quickFilter = 'all'; categoryFilter = ''; areaFilter = ''; }}>
          <strong>{snapshot.stats.total_containers}</strong><span>Total containers</span>
        </button>
        <button type="button" class="stat-card green" onclick={() => { tab = 'containers'; quickFilter = 'empty'; }}>
          <strong>{snapshot.stats.empty}</strong><span>Empty / ready to use</span>
        </button>
        <button type="button" class="stat-card amber" onclick={() => { tab = 'containers'; quickFilter = 'audit'; }}>
          <strong>{snapshot.stats.unknown + snapshot.stats.unrecorded}</strong><span>Unknown / unrecorded</span>
        </button>
        <button type="button" class="stat-card" onclick={() => { tab = 'floorplan'; }}>
          <strong>{snapshot.stats.placed}</strong><span>Placed on floor plan</span>
        </button>
      </section>

      {#if tab === 'containers'}
        <section class="card filter-card">
          <div class="filter-row">
            <input
              type="search"
              placeholder="Find Christmas decorations, Batteries, Dremel, Amiga, Garage…"
              bind:value={search}
            />
            <select bind:value={categoryFilter} aria-label="Filter by category">
              <option value="">All categories ({categories.length})</option>
              {#each categories as cat (cat.id)}
                <option value={cat.name}>{cat.name} ({cat.container_count})</option>
              {/each}
            </select>
            {#if search || categoryFilter || areaFilter || quickFilter !== 'all'}
              <button type="button" class="light btn-sm" onclick={() => { search = ''; categoryFilter = ''; areaFilter = ''; quickFilter = 'all'; }}>
                Reset
              </button>
            {/if}
          </div>
          <div class="pill-group">
            <button type="button" class="pill" class:active={quickFilter === 'all'} onclick={() => { quickFilter = 'all'; }}>All</button>
            <button type="button" class="pill" class:active={quickFilter === 'empty'} onclick={() => { quickFilter = 'empty'; }}>Empty / Available</button>
            <button type="button" class="pill" class:active={quickFilter === 'audit'} onclick={() => { quickFilter = 'audit'; }}>Needs audit</button>
            <button type="button" class="pill" class:active={quickFilter === 'unlabelled'} onclick={() => { quickFilter = 'unlabelled'; }}>Unlabelled</button>
            <button type="button" class="pill" class:active={quickFilter === 'unplaced'} onclick={() => { quickFilter = 'unplaced'; }}>Unplaced on map</button>
          </div>
        </section>

        <div class="split-layout">
          <aside class="card area-sidebar">
            <h4>Locations</h4>
            <button type="button" class="area-btn" class:active={areaFilter === ''} onclick={() => { areaFilter = ''; }}>
              <span>All locations</span><span class="muted">{containers.length}</span>
            </button>
            {#each areaCounts as [loc, cnt] (loc)}
              <button type="button" class="area-btn" class:active={areaFilter === loc} onclick={() => { areaFilter = loc; }}>
                <span class="mono small">{loc}</span><span class="muted">{cnt}</span>
              </button>
            {/each}
          </aside>

          <section class="card table-card">
            <div class="table-head">
              <strong>Showing {filteredContainers.length} containers</strong>
              {#if categoryFilter}
                <button type="button" class="light btn-xs" onclick={() => { fpInitialCategory = categoryFilter; fpInitialQuick = 'all'; tab = 'floorplan'; }}>
                  Show "{categoryFilter}" on floor plan →
                </button>
              {:else if quickFilter === 'empty'}
                <button type="button" class="light btn-xs" onclick={() => { fpInitialCategory = ''; fpInitialQuick = 'empty'; tab = 'floorplan'; }}>
                  Show empty boxes on floor plan →
                </button>
              {/if}
            </div>

            {#if filteredContainers.length === 0}
              <div class="empty-panel muted">No containers match your filters.</div>
            {:else}
              <div class="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Contents / Status</th>
                      <th>Container</th>
                      <th>Location</th>
                      <th>Label</th>
                      <th>Notes</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {#each filteredContainers as box (box.id)}
                      <tr>
                        <td>
                          {#if box.categories.length}
                            <div class="chips">
                              {#each box.categories as cat}
                                <button type="button" class="cat-chip clickable" onclick={() => { categoryFilter = cat; }}>{cat}</button>
                              {/each}
                            </div>
                          {:else}
                            <span class="status-tag {box.status}">{box.status.toUpperCase()}</span>
                          {/if}
                        </td>
                        <td>
                          <strong>{box.label || box.kind}</strong>
                          {#if box.label}<div class="small muted">{box.kind}</div>{/if}
                          {#if Object.keys(box.attrs).length}
                            <div class="chips">
                              {#each Object.entries(box.attrs) as [k, v]}
                                <span class="chip">{k}: {v}</span>
                              {/each}
                            </div>
                          {/if}
                        </td>
                        <td>
                          <span class="mono small">{box.location_path || '—'}</span>
                          {#if box.spatial}
                            <div class="small muted">On map ({box.spatial.x_m.toFixed(1)}m, {box.spatial.y_m.toFixed(1)}m{box.spatial.z_m != null ? `, z=${box.spatial.z_m}m` : ''})</div>
                          {/if}
                        </td>
                        <td>
                          {#if canEdit}
                            <button type="button" class="label-btn" class:labelled={box.labelled} onclick={() => toggleLabelled(box)} title="Toggle physical label">
                              {box.labelled ? '[x]' : '[ ]'}
                            </button>
                          {:else}
                            <span class="mono small">{box.labelled ? '[x]' : '[ ]'}</span>
                          {/if}
                        </td>
                        <td class="small muted">{box.notes}</td>
                        <td class="row-actions">
                          {#if box.spatial}
                            <button type="button" class="quiet" onclick={() => { focusContainerId = box.id; tab = 'floorplan'; }}>Map</button>
                          {/if}
                          {#if canEdit}
                            <button type="button" class="quiet" onclick={() => openEditContainer(box)}>Edit</button>
                          {/if}
                        </td>
                      </tr>
                    {/each}
                  </tbody>
                </table>
              </div>
            {/if}
          </section>
        </div>

      {:else if tab === 'floorplan'}
        <StorageFloorPlan
          siteplan={snapshot.siteplan}
          {containers}
          {categories}
          {canEdit}
          {focusContainerId}
          initialCategory={fpInitialCategory}
          initialQuickFilter={fpInitialQuick}
          onSyncPlan={syncSitePlan}
          onEditContainer={c => openEditContainer(c)}
          onPlaceAtSpot={(c, spot) => {
            if (c) openEditContainer(c, spot);
            else openNewContainer({ location_segments: spot.suggested_segments, spatial: { level_id: spot.level_id, x_m: spot.x_m, y_m: spot.y_m } });
          }}
          onRemoveFromMap={removeFromMap}
          onRequestLogin={() => { showLogin = true; }}
        />

      {:else}
        <section class="card cat-panel">
          <div class="cat-top">
            <input type="search" placeholder="Filter categories…" bind:value={catSearch} />
            {#if canEdit}
              <form class="inline-form" onsubmit={addCategory}>
                <input type="text" placeholder="New category name…" bind:value={newCatName} />
                <button type="submit" class="primary btn-sm" disabled={!newCatName.trim()}>+ Add category</button>
              </form>
            {/if}
          </div>
          <div class="cat-grid">
            {#each filteredCategories as cat (cat.id)}
              <div class="cat-card">
                <div class="cat-card-head">
                  <button type="button" class="cat-title-btn" onclick={() => { categoryFilter = cat.name; quickFilter = 'all'; tab = 'containers'; }}>
                    <strong>{cat.name}</strong>
                  </button>
                  <span class="count">{cat.container_count}</span>
                </div>
                <div class="cat-card-actions">
                  <button type="button" class="quiet" onclick={() => { fpInitialCategory = cat.name; fpInitialQuick = 'all'; tab = 'floorplan'; }}>On map</button>
                  {#if canEdit}
                    <button type="button" class="quiet" onclick={() => renameCategory(cat)}>Rename</button>
                    <button type="button" class="quiet" onclick={() => { mergeSource = cat; mergeTargetId = categories.find(x => x.id !== cat.id)?.id ?? 0; }}>Merge</button>
                  {/if}
                </div>
              </div>
            {/each}
          </div>
        </section>
      {/if}
    {/if}
  </main>
</div>

<!-- Sign-in Modal -->
{#if showLogin}
  <div class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Admin sign in">
    <form class="card modal" onsubmit={signIn}>
      <div class="pop-head">
        <h3>Sign in to edit storage</h3>
        <button type="button" class="quiet" onclick={() => { showLogin = false; }}>Close</button>
      </div>
      <label>
        Admin token
        <input type="password" bind:value={token} autocomplete="current-password" required />
      </label>
      {#if loginError}<div class="banner err">{loginError}</div>{/if}
      <div class="modal-actions">
        <button type="submit" class="primary" disabled={busy || !token}>Sign in</button>
        <button type="button" class="light" onclick={() => { showLogin = false; }}>Cancel</button>
      </div>
    </form>
  </div>
{/if}

<!-- Container Add / Edit Modal -->
{#if editModal}
  <div class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Edit container">
    <form class="card modal modal-lg" onsubmit={saveContainerModal}>
      <div class="pop-head">
        <h3>{editModal.id ? 'Edit container' : 'Add container'}</h3>
        <button type="button" class="quiet" onclick={() => { editModal = null; }}>Close</button>
      </div>

      <div class="grid-2">
        <label>
          Container kind
          <input type="text" list="container-kinds" bind:value={editModal.kind} required />
          <datalist id="container-kinds">
            {#each knownKinds as k}<option value={k}></option>{/each}
          </datalist>
        </label>
        <label>
          Optional label / name
          <input type="text" placeholder="e.g. Box #4 or Top drawer" bind:value={editModal.label} />
        </label>
      </div>

      <div class="grid-2">
        <label>
          Status
          <select bind:value={editModal.status}>
            {#each STATUSES as st}<option value={st}>{st}</option>{/each}
          </select>
        </label>
        <label class="check-row">
          <input type="checkbox" bind:checked={editModal.labelled} />
          Physically labelled on box ([x])
        </label>
      </div>

      {#if editModal.status === 'occupied'}
        <div class="field-block">
          <span>Categories inside</span>
          <div class="chips">
            {#each editModal.categories as cat}
              <span class="cat-chip">
                {cat}
                <button type="button" class="chip-x" onclick={() => { if (editModal) editModal.categories = editModal.categories.filter(x => x !== cat); }}>×</button>
              </span>
            {/each}
          </div>
          <div class="inline-form">
            <input
              type="text"
              list="all-categories"
              placeholder="Pick or type a category (e.g. Batteries)…"
              bind:value={editModal.newCategoryInput}
              onkeydown={e => { if (e.key === 'Enter') { e.preventDefault(); addCategoryChip(); } }}
            />
            <datalist id="all-categories">
              {#each categories as cat}<option value={cat.name}></option>{/each}
            </datalist>
            <button type="button" class="light btn-sm" onclick={addCategoryChip}>+ Add</button>
          </div>
        </div>
      {/if}

      <label>
        Location path (dot-separated, e.g. Garage.office or House.crawlspace_right)
        <input type="text" class="mono" list="all-areas" bind:value={editModal.locationPath} placeholder="Garage.office" />
        <datalist id="all-areas">
          {#each areaCounts as [loc]}
            {#if loc !== 'Unassigned'}<option value={loc}></option>{/if}
          {/each}
        </datalist>
      </label>

      <label>
        Notes (models, specifics, shelf position)
        <textarea rows="2" bind:value={editModal.notes} placeholder="e.g. AA/AAA lithium + charger"></textarea>
      </label>

      {#if editModal.spatial}
        <div class="grid-2">
          <label>
            Height z (m)
            <input type="number" step="0.1" bind:value={editModal.zInput} placeholder="e.g. 1.2" />
          </label>
          <label>
            Mount
            <select bind:value={editModal.mount}>
              <option value="">Unspecified</option>
              {#each MOUNTS as m}<option value={m}>{m}</option>{/each}
            </select>
          </label>
        </div>
      {/if}

      <div class="field-block">
        <div class="pop-head">
          <span>Vertical height (optional — omitted if blank)</span>
          {#if editModal.zInput.trim() !== ''}
            <button type="button" class="quiet" onclick={() => {
              if (!editModal) return;
              const b = deriveHeightBand(Number(editModal.zInput));
              if (b) editModal.height = b;
            }}>Auto from z</button>
          {/if}
        </div>
        <div class="pill-group">
          <button type="button" class="pill" class:active={editModal.height === ''} onclick={() => { if (editModal) editModal.height = ''; }}>None</button>
          {#each HEIGHT_BANDS as b}
            <button type="button" class="pill" class:active={editModal.height === b} onclick={() => { if (editModal) editModal.height = b; }}>
              {b[0].toUpperCase() + b.slice(1)}
            </button>
          {/each}
        </div>
      </div>

      <div class="field-block">
        <div class="pop-head">
          <span>Extra attributes (optional)</span>
          <button type="button" class="quiet" onclick={() => { if (editModal) editModal.extraAttrs = [...editModal.extraAttrs, { key: '', value: '' }]; }}>+ Add attribute</button>
        </div>
        {#each editModal.extraAttrs as row, idx (idx)}
          <div class="attr-row">
            <input type="text" placeholder="key (e.g. shelf)" bind:value={row.key} />
            <input type="text" placeholder="value (e.g. top)" bind:value={row.value} />
            <button type="button" class="quiet" onclick={() => { if (editModal) editModal.extraAttrs = editModal.extraAttrs.filter((_, i) => i !== idx); }}>×</button>
          </div>
        {/each}
      </div>

      {#if modalError}<div class="banner err">{modalError}</div>{/if}

      <div class="modal-foot">
        {#if editModal.id}
          {@const existing = containers.find(c => c.id === editModal?.id)}
          {#if existing}
            <button type="button" class="danger btn-sm" onclick={() => deleteContainer(existing)}>Delete</button>
          {/if}
        {:else}
          <span></span>
        {/if}
        <div class="modal-actions">
          <button type="button" class="light" onclick={() => { editModal = null; }}>Cancel</button>
          <button type="submit" class="primary" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
        </div>
      </div>
    </form>
  </div>
{/if}

<!-- Merge Category Modal -->
{#if mergeSource}
  <div class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Merge category">
    <form class="card modal" onsubmit={confirmMerge}>
      <div class="pop-head">
        <h3>Merge "{mergeSource.name}"</h3>
        <button type="button" class="quiet" onclick={() => { mergeSource = null; }}>Close</button>
      </div>
      <p class="small muted">Move all containers tagged with "{mergeSource.name}" into another category and remove "{mergeSource.name}".</p>
      <label>
        Target category
        <select bind:value={mergeTargetId}>
          {#each categories.filter(c => c.id !== mergeSource?.id) as cat (cat.id)}
            <option value={cat.id}>{cat.name} ({cat.container_count})</option>
          {/each}
        </select>
      </label>
      <div class="modal-actions">
        <button type="submit" class="primary">Merge</button>
        <button type="button" class="light" onclick={() => { mergeSource = null; }}>Cancel</button>
      </div>
    </form>
  </div>
{/if}
