/* The data products/scene_browser.py writes into the page as JSON, and the shapes the viewer's
   scripts hand one another. Values Python may leave out are optional; values it writes as null
   (a non-finite number becomes null) say so. The shapes are type aliases rather than interfaces
   so a record stays assignable to Record<string, unknown> where the inspector reads its fields
   by name. */

type Vec2 = [number, number];
type Vec3 = [number, number, number];
/** Red, green and blue from 0 to 1. */
type Colour = [number, number, number];
/** West, south, east and north. */
type Extent = [number, number, number, number];

/** A payload kept in a hashed script beside the page; scene_asset_loader verifies it on load. */
type SceneAssetFile = {path: string; sha256: string; payload_sha256: string};
type SceneAssetReference = {
    scene_asset: {
        kind: "raster_image" | "vector_rings" | "layer_geometry" | "value_grid" | "model_cells";
        parts?: SceneAssetFile[];
        /** The record fields a layer's geometry file holds. */
        fields?: string[];
    } & Partial<SceneAssetFile>;
};

/** The fields of a record that say where it came from and how far it can be trusted. */
type EvidenceRecord = {
    role?: unknown;
    qualification?: unknown;
    dataset_manifest?: unknown;
    scientific_metadata?: unknown;
};

/** A surface's ``vertex_count`` vertices and ``triangle_count`` triangles in meshoptimizer's
    codecs (``geometry_codec`` ``meshopt``, scientific_scene.compressed_surface), as base64: each
    vertex in the vertex codec as it is stored, 16-bit steps of ``quantization_step_m`` from
    ``quantization_origin_m`` and two bytes of zeros (``encoding`` ``quantized_uint16``) or
    float32 (offsets from ``render_origin_m`` where ``encoding`` is ``local_float32``), and the
    triangles in the triangle codec. */
type SceneMeshRecord = {
    vertices: string;
    faces: string;
    geometry_codec: "meshopt";
    vertex_count: number;
    triangle_count: number;
    encoding?: string;
    render_origin_m?: Vec3;
    quantization_origin_m?: Vec3;
    quantization_step_m?: Vec3;
};

type SceneGeologySurface = SceneMeshRecord & {name: string; colour: Colour; visible_default?: boolean};

type SceneBodyPart = {
    part: number;
    closed?: boolean;
    volume_m3?: number | null;
    strike_length_m?: number | null;
    across_strike_width_m?: number | null;
    vertical_extent_m?: number | null;
    depth_to_top_m?: number | null;
    depth_to_base_m?: number | null;
    strike_azimuth_deg?: number | null;
    dip_deg?: number | null;
    elongation?: number | null;
    transverse_ratio?: number | null;
    mean_inclination_deg?: number | null;
    mean_declination_deg?: number | null;
    top_easting_m: number;
    top_northing_m: number;
    top_elevation_m?: number | null;
    ground_elevation_m?: number | null;
    centroid_easting_m: number;
    centroid_northing_m: number;
    centroid_elevation_m?: number | null;
    centroid_basis?: string;
    orientation_basis?: string;
    orientation_basis_description?: string;
};

/** The geometry a layer that opens hidden keeps in a file beside the page until it is shown. */
type SceneLayerGeometry = {
    vertices?: string;
    faces?: string;
    uv?: string;
    doi_solid?: SceneMeshRecord;
    beyond_doi?: SceneMeshRecord;
    display_shell?: SceneMeshRecord;
};

/** How a drawn shell's surface was made: how many times finer than its model's cells it was
    contoured, the Gaussian its model was smoothed by in cells (0 as inverted) and the Taubin
    filter its surface then took (0 iterations for none). */
type SceneSurfaceSmoothing = {
    refine: number;
    model_sigma_cells: number;
    taubin_iterations: number;
    taubin_pass_band: number;
};

/** A shell's vertices, faces, solid, part beyond the depth of investigation and faint whole are
    on the record, or in the file its ``geometry`` names until the shell is first shown. */
type SceneBody =Partial<SceneMeshRecord> & EvidenceRecord & {
    geometry?: SceneAssetReference;
    name: string;
    colour: Colour;
    /** A pattern drawn over the shell (``scene_compose.SHELL_PATTERNS``): ``stripes``. */
    pattern?: string;
    /** The fixed scale the shell is coloured on (a key of the scene's ``shell_scales``), its
        level in the scale's unit and its place along the scale's bar, 0 to 1
        (``scene_compose.shell_scale_place``); none for a shell of no scale. */
    scale?: string;
    scale_value?: number;
    scale_position?: number;
    stem?: string;
    /** The part of the layer tree the shell is listed in: ``magnetics``, ``ip`` or ``coincidence``. */
    category?: string;
    scope?: string;
    scope_area?: string;
    scope_method?: string;
    scope_lines?: string;
    /** The shell's inversion covers every area of the view: it heads no area, and the tree lists
        it licence-wide. */
    licence_wide?: boolean;
    /** The run the shell's inversion is of. */
    run_id?: string;
    /** Why the shell is drawn within less than its run's footprint (a licence-wide magnetic
        model, left out where the view's area models show the ground). */
    drawn_within_basis?: string;
    quantity?: string;
    unit?: string;
    level?: number | string | null;
    level_kind?: string;
    level_tag?: string;
    percentile?: number | null;
    visible_default?: boolean;
    leading?: boolean;
    planning_excluded?: boolean;
    shown_despite_exclusion?: boolean;
    exclusion_reason?: string;
    planning_use?: string;
    doi_solid?: SceneMeshRecord;
    /** A magnetic shell's part beyond its depth of investigation, drawn dotted on demand, and the
        index and level it lies beyond, which the record keeps while the part waits in a file. */
    beyond_doi?: SceneMeshRecord;
    beyond_doi_basis?: string;
    display_shell?: SceneMeshRecord;
    inside_doi_fraction?: number | null;
    inside_doi_basis?: string;
    doi_constrained_fraction?: number | null;
    doi_basis?: string;
    depth_to_top_m?: number | null;
    volume_m3?: number | null;
    parts?: SceneBodyPart[];
    calibration_state?: string;
    quantity_calibration?: {
        unit?: string | null;
        source_unit?: string | null;
        calibration_scale?: number | null;
        calibration_offset?: number | null;
    } | null;
    render_method?: string;
    /** How the surface drawn for the shell was made (``scene_compose.drawn_surface``). */
    surface_smoothing?: SceneSurfaceSmoothing | null;
    display_cell_m?: number | null;
    /** A body drawn from model cells (a deposit body): its cells, which the view draws on their
        faces where the reader asks (``scene_coincidence.cell_record``, SceneLook.cellBody): the
        lower corner of their box, the cell, the cells along x, y and z, and which the body holds,
        one bit each, x fastest, in base64. */
    cell_mask?: {origin: number[]; cell: number; shape: number[]; held: string};
    /** The pieces of the surface the shell is drawn as (its solid, or its own surface where that
        is the solid), measured where they were made (``scene_solids.solid_pieces``). */
    solid_pieces?: SceneSolidPieces;
    boundary_closure?: string;
    fit_status?: string;
    doi_state?: string;
    decision_use?: string;
    decision_basis?: string;
    node_id?: string;
    /** How many members of its model's sensitivity ensemble draw the body
        (``scene_certainty.certainty_shells``). */
    member_agreement?: SceneMemberAgreement;
    /** A shell's certain core (every member draws it) or widest extent (any member does), drawn
        with the shell named by ``certainty_of`` (its ``node_id``). */
    certainty?: 'core' | 'widest';
    certainty_of?: string;
    /** The ground a magnetic and a chargeable body both hold (``scene_coincidence``). */
    coincidence?: SceneCoincidence;
    /** A body a deposit-hypotheses run ranked (``scene_deposits``). */
    deposit?: SceneDeposit;
};

/** The separate pieces of a shell's drawn surface, as columns, one entry per piece in the order
    the surface's vertices and triangles run, the piece of the most cells first: its number of
    triangles and of vertices, the cells of ``cell_m`` metres of the model's grid whose centres
    it encloses, and its dimensions measured on those cells as a deposit body's are
    (body_dimensions.of_cells). A piece that encloses no cell's centre has none of them (null). */
type SceneSolidPieces = {
    cell_m: number;
    faces: number[];
    vertices: number[];
    cells: number[];
    depth_to_top_m: (number | null)[];
    depth_to_base_m: (number | null)[];
    vertical_extent_m: (number | null)[];
    mean_vertical_thickness_m: (number | null)[];
    plan_length_m: (number | null)[];
    plan_width_m: (number | null)[];
    long_axis_bearing_deg: (number | null)[];
    /** Each piece's characteristics, null for one that encloses no cell's centre; a page
        written before 8 December 2026 has none. */
    characteristics?: (SceneCharacteristics | null)[];
};

/** A body's characteristics, read by the pipeline from its own cells where the view was made
    (body_characteristics.of_cells; the owner's request of 8 December 2026): where it lies, its
    shape and orientation, what the models read in it and how far it can be trusted. A value its
    shape does not support is null, and ``plane`` says why. */
type SceneCharacteristics = {
    kind: string;
    cells: number;
    cell_m: number;
    centroid_m: (number | null)[];
    /** Its spans along its principal axes, longest first. */
    axes_m: (number | null)[];
    shape: string | null;
    equant: boolean;
    /** Its shortest span over its intermediate, which sets whether it has a plane. */
    shortest_to_middle?: number | null;
    plane: 'defined' | 'weakly defined' | 'open at depth' | 'not flattened' | 'too few cells';
    strike_deg: number | null;
    dip_deg: number | null;
    dip_direction_deg: number | null;
    dip_class: string | null;
    strike_length_m: number | null;
    down_dip_extent_m: number | null;
    true_thickness_m: number | null;
    plunge_deg: number | null;
    trend_deg: number | null;
    pieces: number;
    open_base_share: number | null;
    inside_doi_share?: number | null;
    doi_basis?: string | null;
    other_doi_shares?: Record<string, number>;
    /** A piece's: the share of its cells every member of its model's ensemble holds. */
    ensemble_share?: number;
    /** A deposit body's: its inventory's ensemble members, how many draw it and the median share
        of its cells they keep. */
    members?: {count: number; present: number; kept_share: number | null} | null;
    plane_spread_deg?: [number, number] | null;
    /** A piece's: the pieces of the other levels of its shell it shares cells with. */
    levels?: {level: number; pieces: number; depth_to_top_m: number | null; depth_to_base_m: number | null; volume_m3: number}[];
    /** A deposit body's: its inventory's cutoff and depth-of-investigation variants. */
    variants?: {family: string; name: string; level: number; present: boolean; kept_share: number | null;
        depth_to_top_m?: number | null; depth_to_base_m?: number | null; volume_m3?: number | null}[];
    threshold_volume_ratio?: number | null;
    threshold_extent_status?: string | null;
    /** What each model of the view reads in its cells (scene_characteristics.read_properties). */
    properties?: {quantity: string; unit: string; model: string; run: string; cells: number; share: number; p10: number; median: number; p90: number}[];
};

/** A model as a deposit-hypotheses run ranked it for one body. */
type SceneDepositModel = {
    rank: number;
    model: string;
    label: string;
    barren: boolean;
    bayes_factor_vs_barren: number;
    /** The Bayes factor as the run's package prints it (``deposit_hypotheses.factor_text``). */
    factor_text: string;
    relative_weight: number;
};

type SceneDeposit = {
    run: string;
    target: string;
    /** The id its body inventory gives it. */
    body: string;
    /** What the view calls it (SceneInspection.bodyName): a magnetic body in words, "magnetic
        body 09 of the Altan Jim ground survey" (target_table.magnetic_body_words), any other
        body its id. A page written before 8 December 2026 has none, and names it by its id. */
    name?: string;
    /** The area the run assigned the body to, none outside every area. */
    area: string | null;
    /** Its rank among the bodies of its area, by its leading deposit model's Bayes factor. */
    rank: number;
    ranked: number;
    /** Its band as the deposit-body holes read it (deposit_bands.evidence_band): ``barren`` where
        the run ranks barren ground first, else the band of its leading deposit model's Bayes
        factor against barren ground, ``weak`` below 3. */
    evidence?: 'barren' | 'weak' | 'positive' | 'strong' | 'very strong';
    /** The band its leading deposit model's Bayes factor against barren ground falls in whatever
        its run ranks first (deposit_bands.glow_band), which sets its white glow; a page written
        before 30 November 2026 has none, and glows by ``evidence``. */
    glow?: 'weak' | 'positive' | 'strong' | 'very strong';
    /** Its run ranks barren ground above every deposit model: drawn as every other body is,
        solid where it glows and see-through where it does not, its label saying so. */
    barren_first?: boolean;
    /** The kind of body the inventory drew: ``magnetic``, or ``electrical`` (chargeable). */
    method: string;
    model: string;
    /** The fill its quantity takes (color_ramps.BODY_FILL_COLOURS): ``chargeability``,
        ``magnetic`` or ``resistivity``. A page written before the bodies were filled by their
        quantity (7 December 2026) has none, and fills its bodies in their leading deposit
        models' colours. */
    fill?: 'chargeability' | 'magnetic' | 'resistivity';
    /** Its leading deposit model's colour (color_ramps.DEPOSIT_MODEL_COLOURS), on its label's
        dot, its details, the legend and the layer tree, and its fill while the reader colours
        the bodies by deposit model. */
    model_colour?: string;
    level: number;
    unit: string;
    level_basis: string;
    cells: number;
    cell_m: number;
    volume_m3: number;
    depth_from_m: number;
    depth_to_m: number;
    /** Measured on the body's own cells (body_dimensions.of_cells): its height from its highest
        top face to its lowest base face, its volume over its plan area, and its footprint's
        extents along the principal axes of its columns with the first one's bearing, null where
        the footprint is nearly round. A page written before 2 December 2026 has none. */
    vertical_extent_m?: number;
    mean_vertical_thickness_m?: number;
    plan_length_m?: number;
    plan_width_m?: number;
    long_axis_bearing_deg?: number | null;
    leading: SceneDepositModel | null;
    top: SceneDepositModel | null;
    barren_weight: number | null;
    models: SceneDepositModel[];
    /** Its characteristics (body_characteristics.of_inventory_body); a page written before 8
        December 2026 has none. */
    characteristics?: SceneCharacteristics;
};

type SceneMemberAgreement = {
    members: number;
    level: number;
    volume_m3: number;
    core_volume_m3: number;
    widest_volume_m3: number;
    all_members_share: number | null;
    mean_agreement: number | null;
    basis: string;
};

type SceneCoincidenceBody = {
    id: string;
    model: string;
    heading: {scope_area?: string; scope_method?: string; scope_lines?: string};
    level: number;
    unit: string;
    level_basis: string;
    cells: number;
    volume_m3: number;
};

type SceneCoincidence = {
    cells: number;
    cell_m: number;
    volume_m3: number;
    pieces: number;
    depth_to_top_m: number | null;
    elevation_top_m: number;
    magnetic_share: number;
    chargeable_share: number;
    inside_both_doi_share: number | null;
    magnetic_body: SceneCoincidenceBody;
    chargeable_body: SceneCoincidenceBody;
    /** Its depth to base and characteristics, as a geophysical anomaly body's; a page written
        before 8 December 2026 has neither. */
    depth_to_base_m?: number | null;
    characteristics?: SceneCharacteristics;
};

type SceneTerrain = {
    nx: number;
    ny: number;
    extent: Extent;
    /** Elevations, row by row from the south, as base64 float32. */
    z: string;
    min: number;
    max: number;
    display_fallback?: boolean[] | null;
    observed_valid: boolean[];
    derived_interpolated?: boolean[] | null;
    /** The grid's cell east and north in metres, and the rule that set it. */
    cell_m?: [number, number];
    cell_basis?: string;
};

type SurfaceLegend = {
    kind?: string;
    classes?: {colour?: string; opacity?: number | null; label?: string}[];
    colours?: string[];
    bands?: (string | number)[];
    minimum?: number | null;
    maximum?: number | null;
    units?: string;
    unit?: string;
    normalization?: string;
    center?: number | null;
    palette?: string;
    version?: string;
    note?: string;
};

type SceneSurface = EvidenceRecord & {
    name: string;
    extent: Extent;
    /** Its picture; a surface drawn from its values (``value_drape``) has none. */
    image?: string | SceneAssetReference;
    group?: string;
    category?: string;
    /** The sub-area the layer tree lists it under; licence-wide without one. */
    area?: string;
    visible_default?: boolean;
    legend?: SurfaceLegend;
    /** What the image is (``image_kinds.ImageKind``): ``data`` (the default), drawn close up by
        nearest pixel, each screen pixel the image pixel it falls in; a ``surface`` (the deposit
        maps, the zonation's surfaces and the magnetic grids), drawn from its values between its
        cells' centres where it carries a ``value_drape``, else magnified linearly between its
        pixels, its cells' centres, and edged where its opacity reaches one half; or a ``picture`` of the ground
        (the hillshade, a natural colour), magnified linearly between its pixels. */
    image_kind?: 'data' | 'surface' | 'picture';
    /** How the image is drawn close up, as its ``image_kind`` says: ``nearest`` or ``linear``. */
    interpolation?: 'nearest' | 'linear';
    /** A class image, read by its nearest pixel at every distance so its classes never blend. */
    classes?: boolean;
    /** The image's pixels across and up, and the ground cell each stands for in metres. */
    pixels?: [number, number];
    cell_m?: [number, number];
    /** An image of a quantity: its cells' values, one a pixel (scene_values.value_grid), on the
        record or in a file beside the page. */
    values?: SceneValueGrid | SceneAssetReference;
    /** How the page draws a surface from its ``values`` (scene_value_drape.surface_drape). */
    value_drape?: SceneValueDrape;
    /** The drill calculation a programme's collar ground is of (scene_sites). */
    run_id?: string;
};

/** A surface the page draws from its values (scene_value_drape.ts): its palette as 256 red,
    green and blue bytes in base64 from the palette's start to its end, its colour stretch, the
    contours drawn on it, and the name its contours' outline layer knows it by (``contours_of``). */
type SceneValueDrape = {
    palette: string;
    ramp: string;
    normalization: 'linear' | 'symmetric' | 'log';
    minimum: number;
    maximum: number;
    contours?: SceneDrapeContours;
    key?: string;
};

/** The contours drawn on a surface (scene_value_drape.DrapeContours): its levels in order in the
    grid's unit, whether each is heavier, their colours (red, green and blue from 0 to 1) or the
    palette's colour at each level (``scale``), the edge drawn either side of them, which are
    dashed, and the spacings the legend states. */
type SceneDrapeContours = {
    levels: number[];
    heavier: boolean[];
    colouring: 'fixed' | 'scale';
    colour: [number, number, number];
    heavier_colour: [number, number, number];
    halo: [number, number, number] | null;
    dashed_below: number | null;
    dashed: boolean;
    interval: number | null;
    heavier_interval: number | null;
    outer_interval: number | null;
    unit: string;
};

/** A ground image's cell values (scene_values.value_grid): ``width`` by ``height`` 16-bit steps,
    north row first, each ``offset`` plus that many ``step``s in ``unit``, 65535 where a cell has
    none, deflated (zlib, RFC 1950) and in base64. */
type SceneValueGrid = {
    encoding: "deflate_uint16";
    width: number;
    height: number;
    offset: number;
    step: number;
    unit: string;
    data: string;
    /** ``log10`` where the steps are cut in the log10 of the values (a logarithmic scale's
        surface), each value 10 to the power of its step's; linear without it. */
    space?: 'linear' | 'log10';
};

/** A ground image's cell values as the page holds them once inflated (SceneProbe.inflate):
    ``width`` by ``height`` steps, north row first, SceneValueDrape.NO_VALUE where a cell has none,
    each ``offset`` plus that many ``step``s in ``unit``, or ten to the power of that where
    ``space`` is ``log10``. */
type SceneValueCells = {width: number; height: number; offset: number; step: number; unit: string; steps: Uint16Array; space: string};

type TexturedLegend = {
    colours?: string[];
    minimum?: number | null;
    maximum?: number | null;
    units?: string;
    normalization?: string;
    palette?: string;
    note?: string;
    /** A class legend: each class's label and its colour, in the mesh's own colours. */
    classes?: {label: string; colour: string}[];
    /** The shell scale the layer is coloured on (a key of the scene's ``shell_scales``), whose
        bar the legend draws in place of the layer's own ramp. */
    scale?: string;
};

/** A fixed scale shells are coloured on (``color_ramps.shell_scale_legend``): its bar's colours
    evenly from its minimum to its maximum, as the solids draw them, its unit, limits, palette
    and basis, and a tick at each decade, placed 0 to 1 along the bar. */
type ShellScaleLegend = {
    scale: string;
    version?: string;
    palette: string;
    unit: string;
    minimum: number;
    maximum: number;
    normalization: string;
    basis: string;
    colours: string[];
    /** The whole band a value on the scale is coloured from (color_ramps.shell_scale_band): its
        red, green and blue bytes as base64 text, absent on a page written before 8 December
        2026. */
    band?: string;
    decades: {value: number; position: number; text: string}[];
};

/** A dug trench's depth or width: the range its log records, and the view's default where the
    log records none on part (or all) of the trench. */
type TrenchDimension = {
    recorded_m: [number, number] | null;
    default_m: number | null;
    defaulted_share: number;
};

/** A check of a trench's georeference: a recorded position of its start, its end or a point at
    the chainage it records (a sample's GPS fix), and how far it lies from where the log places
    it, or the difference the file itself records. */
type TrenchCheck = {
    code: string;
    stands_for: 'start' | 'end' | null;
    chainage_m: number;
    difference_m: number;
    recorded_difference_m: number | null;
    source: string;
};

/** One logged interval or attitude of a dug trench, as its log records it. */
type TrenchInterval = {
    kind: 'lithology' | 'alteration' | 'mineralisation' | 'vein' | 'structure';
    from_m: number | null;
    to_m: number | null;
    code: string;
    name: string | null;
    intensity: string | null;
    thickness: string | number | null;
    attitude: string | null;
    attitude_check: string | null;
    structure_type: string | null;
    wall: 'left' | 'right' | 'both';
    description: string | null;
    /** The file, layer and row (fid) the interval was read from. */
    source: [file: string, layer: string, row: number];
};

/** A trench drawn as a channel in the ground (``products.dug_trenches``): dug and logged, or
    historical (``historical``), placed by its centre-line and coloured by its logged zones. */
type SceneTrench = {
    id: string;
    historical?: boolean;
    source: string;
    layout: string;
    files: string[];
    /** The ground the channel opens: its centre-line and half its widest width, which the page
        leaves out of the ground and outlines in ``outline_rgb``. */
    footprint?: {line: number[][]; half_width_m: number; outline_rgb?: Colour};
    /** A proposed trench (proposed_trenches.trench_channels) opens the ground at each stretch
        dug and each pit, each a centre-line and half its width at the ground, outlined in
        ``outline_rgb``; ``line`` is its line end to end; ``pieces`` its dug stretches by chainage
        along it (from, to, ``trench`` or ``stepped``), ``pits`` its pits' chainages and
        ``bench_m`` the length of a stepped stretch's benches; the stretches dug neither way are
        gaps; ``proposed`` its details. ``outline_style`` ``dashed`` draws its rims dashed and
        ``cut`` false leaves the ground whole and its channel undrawn, its rims alone outlining
        it on the ground (the looks of a proposed trench put to the owner on 8 December 2026;
        a scene records neither until one is chosen). */
    openings?: {line: number[][]; half_width_m: number}[];
    outline_rgb?: Colour;
    outline_style?: 'dashed';
    cut?: boolean;
    line?: number[][];
    pieces?: [number, number, string][];
    pits?: number[];
    bench_m?: number;
    /** The stretches of its line over the deposit bodies the view draws, by chainage, with the
        body's colour (scene_deposits.trench_crossings), as a hole's ``deposit_crossings``. */
    deposit_crossings?: {from_m: number; to_m: number; colour: string; target: string}[];
    proposed?: SceneProposedTrench;
    /** Logged at one chainage only: no line runs through it, so a square pit marks its one
        logged panel, and it has no length, direction or end of its own. */
    one_chainage?: boolean;
    start: [number, number, number];
    end: [number, number];
    length_m: number | null;
    /** The chainage the channel is drawn over: what its log covers. */
    drawn_m: [number, number];
    azimuth_deg: number | null;
    depth: TrenchDimension;
    width: TrenchDimension;
    georeference: {status: 'measured' | 'unverified'; position_sd_m: number | null; basis: string; checks: TrenchCheck[]};
    placement: {fit: string; records_fitted: number; records_off_line: number; rms_m: number} | null;
    planes: number;
    intervals: TrenchInterval[];
};

/** A textured mesh's vertices, faces and texture coordinates are on the record, or in the file
    its ``geometry`` names until its layer is first shown. */
type SceneTextured = Partial<SceneMeshRecord> & {
    geometry?: SceneAssetReference;
    name: string;
    group?: string;
    category?: string;
    /** The sub-area the layer tree lists it under; licence-wide without one. */
    area?: string;
    /** An IP section's line, and its frame: its top along the ground (east, north, RL), how
        deep it is hung and the depths its ends are ticked at (licence_scene's sections). */
    line_id?: string;
    frame?: {top: number[][]; depth_m: number; tick_m: number};
    /** Texture coordinates as base64 float32. */
    uv?: string;
    image: string | SceneAssetReference;
    /** A section's image on its line's own stretch in its palette's full colour, drawn in place
        of ``image`` (on its shells' fixed scale) while the reader asks for each section's own
        stretch, and the legend it has then. */
    stretch_image?: string | SceneAssetReference;
    stretch_legend?: TexturedLegend;
    interpolation?: string;
    alpha?: number | null;
    visible_default?: boolean;
    legend?: TexturedLegend;
    /** A layer of sample markers (licence_scene._markers: four vertices to a marker, in order,
        around its centre a third of its size above its ground point): the smallest marker's
        circumradius in metres, which the page grows every marker by far off. */
    marker_radius_m?: number;
    /** A dug trench's channel: drawn opaque and only from inside, listed under Drilling,
        labelled at its start and picked for its details. */
    trench?: SceneTrench;
    /** The box its vertices span (west, south, low, east, north, high; metres). */
    extent_m?: number[];
};

/** A feature the toolbar's search box finds (SceneSearch): the inspector's key of the feature
    (or an area's ``area:<k>``, a section's ``section:<index>``), its id or name as recorded, its
    kind in English, further words it is found by, the area it is listed under and a note that
    tells it from a feature of the same name (a deposit body's rank, model and weight). */
type SearchItem = {key: string; name: string; kind: string; also?: string[]; area?: string; note?: string};

/** The view a link records (SceneLink): the point the camera turns about (easting, northing and RL
    in metres), its yaw, tilt, distance (displayed metres) and lens shift; the vertical
    exaggeration, language and panel open; the ground image (a layer tag, or ``none``) and its
    opacity; and the tags of the layers shown that open hidden (``on``) and hidden that open
    shown (``off``). */
type LinkPose = {pivot: number[]; yaw: number; pitch: number; distance: number; shift: [number, number]};
type LinkState = {pose?: LinkPose; vexag?: number; language?: string; panel?: string | null; drape?: string; opacity?: number; on: string[]; off: string[]};

type OverlayRing = {
    pts: number[][];
    /** An IP line's chainage at each of its points, in metres (licence_scene.line_overlay),
        which the view ticks and numbers. */
    stations?: number[];
    cls?: string;
    lift?: number;
    label?: string;
    title?: string;
    attributes?: Record<string, unknown>;
    historical_hole?: SceneDrillhole;
    /** A trench a drill calculation designed, with what its details show. */
    proposed_trench?: SceneProposedTrench;
};

/** A programme trench of a drill calculation, as its run records it (products/proposed_trenches). */
type SceneProposedTrench = {
    id: string;
    run: string;
    /** How many programme trenches its run drew. */
    drawn: number;
    design_id: string;
    region_id: string;
    /** What it tests: a target volume, or a near miss, shared surface anomaly or glowing
        deposit-hypothesis body, none of them a target. */
    ground_kind: "target" | "near miss" | "shared anomaly" | "deposit body";
    programme_rank: number | null;
    length_m: number | null;
    azimuth_deg: number | null;
    strike_deg: number | null;
    strike_source: string | null;
    angle_to_strike_deg: number | null;
    trench_m: number | null;
    stepped_m: number | null;
    pits: number | null;
    undug_m: number | null;
    shortened_m: number | null;
    volume_m3: number | null;
    samples: number | null;
    cost_usd: number | null;
    information_gain_nats: number | null;
    information_gain_se_nats: number | null;
    expected_target_m: number | null;
    target_m_p10: number | null;
    target_m_p90: number | null;
    crossing_fraction: number | null;
    slope_max_deg: number | null;
    /** The kinds of surface evidence that agree over a shared anomaly. */
    families: string[];
    persistence_max_in_reach: number | null;
    /** Its place among its ground's programme trenches laid along the ground's strike (1 for the
        first chosen), how far along the strike it lies from the first, and the information its
        channel samples add to those of the ground's trenches chosen before it; with its ground's
        trenches in their order along the strike and the first of them. A page written before
        8 December 2026 has none. */
    ground_trench?: number | null;
    along_strike_m?: number | null;
    added_information_nats?: number | null;
    added_information_se_nats?: number | null;
    ground_trenches?: string[];
    first_trench?: string | null;
    /** A deposit-body trench's body: its id and key in its deposit-hypotheses run, its leading
        deposit model with that model's Bayes factor against barren ground and band of evidence,
        its rank in its area, the metres the trench exposes across its own cells, and the
        deposit-body hole also drilled through it. None on trenches of other grounds. */
    body_id?: string | null;
    body_target?: string | null;
    body_model_label?: string | null;
    body_bayes_factor?: number | null;
    body_band?: string | null;
    /** Where its run ranks barren ground first: that the trench is dug on its evidence. */
    body_flag?: string | null;
    body_area_rank?: number | null;
    body_area_ranked?: number | null;
    body_m?: number | null;
    body_hole?: string | null;
    /** How a hole-value run classes a deposit-body trench by what it would tell about its body
        against its cost, at its base rate of record (``base_rate``), a further trench along the
        body's strike a continuity trench; null where none valued it. */
    trench_class?: "exploration trench" | "not worth digging" | "not costed" | "continuity trench" | null;
    value_of_information_usd?: number | null;
    net_value_of_information_usd?: number | null;
    value_run?: string | null;
    base_rate?: "low" | "high" | null;
    /** Its class and values at each base rate (hole_value.at_base_rates). */
    at_base_rates?: SceneBaseRateValue[];
    /** The channel as its design states it (proposed_trenches.dimensions): dug to ``depth_m``,
        its floor ``floor_width_m`` wide and its walls sloped ``wall_slope_h_per_v``, so
        ``top_width_m`` at the ground; each pit ``pit_width_m`` square and ``pit_depth_m`` deep.
        A page written before 30 November 2026 has none. */
    depth_m?: number;
    floor_width_m?: number;
    wall_slope_h_per_v?: number;
    top_width_m?: number;
    pit_width_m?: number;
    pit_depth_m?: number;
    source?: string;
    /** Where it was kept though no vehicle reaches any point of it, "unreachable", and the
        footnote the asterisk after its id refers to (collar_sites.site_footnote); null otherwise. */
    site_flag?: string | null;
    site_note?: string | null;
    /** The length over the ground of the shortest vehicle route to its nearest point from
        outside the licence or a declared track (site_reach); null where none reaches it or the
        run did not apply the vehicle reach. */
    route_length_m?: number | null;
};

type SceneOverlay = EvidenceRecord & {
    name?: string;
    title?: string;
    category?: string;
    /** The sub-area the layer tree lists it under; licence-wide without one. */
    area?: string;
    visible_default?: boolean;
    /** What its outlines' labels name, which ranks them among the scene's labels and places
        them: the view's areas, observed lines (the IP lines), trenches (historical or proposed,
        each named at its first point whatever its size on the screen) or any other feature. */
    label_role?: 'area' | 'line' | 'trench' | 'feature';
    /** How its outlines are drawn: a dotted line (the areas'), else a solid line. */
    line_style?: 'dotted';
    /** Below a half, its outlines are contours, drawn at the contours' weight
        (SceneLines.weightOf): the contours drawn between a grid's cell centres. */
    line_width?: number;
    /** The ``value_drape.key`` of the surface whose contours these are: while that surface is
        the ground image and the page draws its contours on it, these are left undrawn. */
    contours_of?: string;
    classes: {key: string; colour: Colour; label: string; count: number}[];
    rings: OverlayRing[] | SceneAssetReference;
};

type DepthInterval = {from_m?: number | null; to_m?: number | null};

type HistoricalRecord = {
    samples?: (DepthInterval & Record<string, unknown>)[];
    lithology?: (DepthInterval & {description?: string})[];
    assay_channels?: {field: string; label: string; unit?: string; maximum?: number | null; peak?: DepthInterval | null}[];
    register?: Record<string, unknown>;
};

type SceneDrillhole = EvidenceRecord & {
    id: string;
    label?: string;
    title?: string;
    kind?: string;
    stage?: string;
    /** The sub-area holding its collar, which the layer tree lists it under. */
    area?: string;
    e: number;
    n: number;
    z: number;
    e1?: number;
    n1?: number;
    z1?: number;
    depth_m?: number | null;
    /** A historical hole located on its map whose depth was never recorded: drawn as a post on
        its collar (its path), nothing below the ground. */
    collar_only?: boolean;
    /** The stretches of the hole inside the deposit-hypothesis bodies the view draws
        (scene_deposits.hole_crossings), each drawn in its body's colour while that body is shown. */
    deposit_crossings?: SceneDepositCrossing[];
    body?: string;
    part?: number;
    coordinate_mode?: string;
    display_extent_m?: number | null;
    depth_extent_basis?: string;
    path_basis?: string;
    position_basis?: string;
    elevation_basis?: string;
    survey_record?: string;
    azimuth_reference?: string;
    azimuth_deg?: number | null;
    dip_deg?: number | null;
    rig?: string;
    core_size?: string;
    reported_depth_m?: number | null;
    target_intercept_from_m?: number | null;
    target_intercept_to_m?: number | null;
    model_intervals?: (DepthInterval & {model?: string})[];
    historical?: HistoricalRecord | null;
    /** A hole a drill calculation designed (products/proposed_holes.py). */
    proposal?: SceneProposal;
    logs?: {label: string; unit?: string; intervals?: Record<string, unknown>[]}[];
};

/** A stretch of a hole inside a deposit-hypothesis body: its depths along the hole, the body by
    its run's target, its id, its rank among its area's bodies and its leading deposit model, the
    colour it is drawn in and the body's node, whose visibility it follows. */
type SceneDepositCrossing = {
    from_m: number;
    to_m: number;
    target: string;
    body: string;
    rank: number;
    ranked: number;
    area?: string | null;
    leading_model?: string | null;
    colour: string;
    node_id: string;
    read_by: string;
};

type SceneBlock = {scope: string; title: string; facts: string; note?: string};

type SceneDocument = {
    title?: string;
    project?: string;
    run_id?: string;
    status?: string;
    method?: string;
    epsg?: number | null;
    coordinate_mode?: string;
    coordinate_basis?: string;
    frame?: {horizontal_crs?: string; vertical_datum?: string} | null;
    origin: Vec3;
    bounds: {emin: number; emax: number; nmin: number; nmax: number; zmin: number; zmax: number};
    view_span_m?: number | null;
    surface_elevation_m: number;
    core_depth_m?: number | null;
    terrain?: SceneTerrain | null;
    bodies: SceneBody[];
    blocks?: SceneBlock[];
    geology?: SceneGeologySurface[];
    surfaces?: SceneSurface[];
    textured?: SceneTextured[];
    overlays?: SceneOverlay[];
    boundary?: number[][][];
    drillholes?: SceneDrillhole[];
    /** What each drill programme drawn asks of a collar and a hole, which the hole sketch
        reads a sketched hole by. */
    collar_rules?: SceneCollarRules[];
    drill_log_channel?: string;
    drill_documents?: {url: string; label: string}[];
    focus_areas?: {name: string; bounds: Extent; elevation_m: number}[];
    scene_notes?: string[];
    translations?: Record<string, Record<string, string>>;
    /** The ground's opacity over the shells, sections, surfaces and holes beneath it, at the image
        opacity the page opens with (1); the image opacity control scales it. */
    ground_opacity_over_solids?: number;
    /** The declared magnetic levels an inversion has no shell at. */
    absent_shells?: SceneAbsentShell[];
    /** The fixed scales the shells, and the sections drawn on them, are coloured on, by name. */
    shell_scales?: Record<string, ShellScaleLegend>;
    /** The cells of each 3-D model the shells are drawn from (scene_model_cells.model_cells),
        which the page's sections and volumes are drawn from. */
    models?: SceneModel[];
};

/** A 3-D model's cells as the scene carries them (scene_model_cells): its octree's lowest
    corner, finest cell's side, root cells along each axis, depth and cell count, and as
    deflated base64 text its node codes (a byte a node, depth first) and, a cell at a time in
    the octree's order, its value (float32), flags (a byte), tent reaches (six bytes, eighths
    of its side: below and above its centre along each axis) and the pairs (uint32) of cells
    whose tents cut another's. */
type SceneModelCellsRecord = {
    encoding: "octree_cells"; origin: Vec3; finest_m: number; roots: [number, number, number]; depth: number; count: number;
    tree: string; values: string; flags: string; reach: string; cuts: string;
    /** Each cell's depth-of-investigation index (float32), absent on a page written before the
        cells carried it. */
    doi?: string;
};
/** A 3-D model the page can cut sections through and draw as a volume: its key (its shells'
    scope and quantity), quantity, unit, the shell scale it is coloured on, whether it is
    drawn between centres in log10, the index and level its depth of investigation is judged
    by, whether it has a part beyond it a volume draws on demand, how many of its cells are
    inside, its own colour stretch and its cells, written into the page or in a file beside
    it. */
type SceneModel = {
    key: string; scope: string; quantity: string; unit: string; scale: string; log: boolean;
    doi_basis: string; beyond_doi: boolean; inside: number;
    /** The level its depth-of-investigation index is judged at, and how many stations the
        packages' running median of a section's DOI depth spans (ip_section_display
        DOI_MEDIAN_STATIONS); absent on a page written before the models carried them. */
    doi_level?: number; doi_median?: number;
    /** The core depth its run drew its bodies to, below the ground; null for none, absent on a
        page written before the models carried it. */
    core_depth_m?: number | null;
    /** Absent on a page written before the models carried their stretch. */
    stretch?: ModelStretch;
    cells: SceneModelCellsRecord | SceneAssetReference;
};
/** A model's own 2nd-98th percentile stretch over its cells inside (scene_model_cells.model_stretch):
    its legend, as a section's stretch legend is, its limits' basis, and the band of its
    palette's full colours a value's place on it indexes, red, green and blue bytes as base64
    text. */
type ModelStretch = TexturedLegend & {minimum: number; maximum: number; normalization: string; basis: string; band: string};
/** How a section or a volume of a model colours its values (SceneModelCells.colouring): on the
    model's own stretch or on its shells' fixed scale, the limits (in log10 where ``log``), the
    colours a value's place between them indexes, and the stretch's legend (null on the
    shells' scale). */
type Colouring = {key: "stretch" | "shells"; band: Uint8Array; log: boolean; low: number; high: number; legend: ModelStretch | null};

/** A model's cells as the graphics card reads them (SceneModelCells.gpu), each array a texture
    ``width`` texels wide. */
type SceneModelGpu = {cellF: Float32Array; cellI: Int32Array; nodes: Int32Array; lists: Int32Array; doi: Int32Array; width: number};

/** What a drill calculation asks of a collar and a hole (scene_sites.collar_rules). */
type SceneCollarRules = {
    run_id: string;
    /** The names of its collar slope and vehicle reach layers among the view's surfaces of
        its ``run_id``; null where it has none. */
    slope_layer: string | null;
    reach_layer: string | null;
    /** The steepest collar it took, in degrees. */
    maximum_terrain_slope_deg: number;
    /** The reach layer's label of a cell a vehicle reaches. */
    reached: string;
    core_size: string;
    /** The rigs it declared; null where its equipment file is not the one it read. */
    rigs: SceneRig[] | null;
};

/** A declared rig: the inclinations below horizontal it drills between and the length it
    drills at its run's core size (contracts.Rig.limit). */
type SceneRig = {name: string; minimum_inclination_deg: number; maximum_inclination_deg: number; depth_limit_m: number};

/** A declared level of a modelled quantity an inversion draws no shell at. */
type SceneAbsentShell = {
    scope: string;
    category?: string;
    run_id?: string;
    scope_area?: string;
    scope_method?: string;
    licence_wide?: boolean;
    quantity: string;
    level: number;
    unit: string;
};

/** A predicted interval of a proposed hole, along the hole and below its collar. */
type ProposedInterval = {
    kind: "deposit body" | "target zone" | "target ground" | "rock" | "grade";
    from_m: number;
    to_m: number;
    vertical_from_m: number;
    vertical_to_m: number;
    region_id?: string;
    minerals?: string[];
    entry_m?: (number | null)[];
    exit_m?: (number | null)[];
    hit_fraction?: number | null;
    expected_target_m?: number | null;
    share?: number[];
    rock?: string;
    element?: string;
    cutoff?: number | null;
    unit?: string;
    probability?: number | null;
    expected_grade?: number | null;
    /** A deposit-body hole's stretch through its body: the body's id, its leading deposit
     * model, that model's Bayes factor against barren ground and its band of evidence. */
    body?: string | null;
    model?: string | null;
    bayes_factor?: number | null;
    band?: string | null;
};

/** Another deposit-hypothesis body a deposit-body hole's planned path crosses. */
type ProposedBodyCrossed = {
    target: string;
    body: string;
    model: string | null;
    band: string;
    from_m: number;
    to_m: number;
};

/** The deposit-hypothesis body a deposit-body hole is aimed through, as its run records it. */
type ProposedDepositBody = {
    target: string | null;
    body: string | null;
    area: string | null;
    rank: number | null;
    ranked: number | null;
    model: string | null;
    model_label: string | null;
    bayes_factor: number | null;
    band: string | null;
    /** Where its run ranks barren ground first: that the hole is drilled on its evidence (the owner's decision of 8 December 2026). */
    flag?: string | null;
    from_m: number | null;
    to_m: number | null;
    metres: number | null;
    crossing_share: number | null;
    crossed: ProposedBodyCrossed[];
};

/** What a drill calculation and its hole-value run say of a proposed hole. */
type SceneProposal = {
    drill_run: string;
    value_run: string | null;
    design_id: string;
    region_id: string;
    candidate: "programme" | "option";
    /** How the run chose it: a target hole, or a near-miss, deposit-body or best exploration hole, none a target. */
    tier?: "target" | "near miss" | "deposit body" | "best exploration";
    /** The body a deposit-body hole is aimed through; null for a hole of another tier. */
    deposit_body?: ProposedDepositBody | null;
    rank: number;
    drawn: number;
    rank_basis: "value" | "programme";
    best: boolean;
    /** Its place in its run's programme, 1 the first; null for a design option. */
    programme_rank?: number | null;
    /** The colour its drill package draws it in ("#rrggbb", color_ramps.proposed_hole_colour),
        which the view draws it in too (SceneInspection.proposedColour). */
    package_colour?: string;
    /** Its class by its hole-value run at the run's base rate of record (``base_rate``); null
        where no hole-value run values it. */
    hole_class: "resource" | "exploration" | "not worth drilling" | null;
    hit_fraction: number | null;
    deviated_hit_fraction: number | null;
    expected_target_m: number | null;
    intervals: ProposedInterval[];
    hole_value_rank?: number;
    candidates?: number;
    information_target?: string | null;
    value_of_information_usd?: number | null;
    value_of_information_se_usd?: number | null;
    hole_cost_usd?: number | null;
    net_value_of_information_usd?: number | null;
    base_rate?: "low" | "high" | null;
    /** Its class and values at each base rate (hole_value.at_base_rates). */
    at_base_rates?: SceneBaseRateValue[];
    /** Where it was kept though no site met the collar slope limit and the vehicle reach, which
        of them its site breaks ("too steep", "unreachable", or both joined by "; "), and the
        footnote the asterisk after its id refers to (collar_sites.site_footnote); null otherwise. */
    site_flag?: string | null;
    site_note?: string | null;
    /** The terrain's slope at its collar across the slope baseline, as the search read it
        (planning.collar_slopes), and the length over the ground of the shortest vehicle route to
        its collar from outside the licence or a declared track (site_reach), null where none
        reaches it; a page written before 8 December 2026 has neither. */
    terrain_slope_deg?: number | null;
    route_length_m?: number | null;
};

/** A proposed hole's or trench's class and values at one published base rate, as its
    hole-value run gives them. */
type SceneBaseRateValue = {
    rate: "low" | "high";
    class: string;
    value_of_information_usd: number | null;
    net_value_of_information_usd: number | null;
};

/** One recorded interval or point reading under a drill log channel. */
type DrillLogRecord = {
    from_m?: number;
    to_m?: number;
    depth_m?: number | null;
    value: number | string | null;
    raw_value?: string;
    qualifier?: string;
    error_unit?: string;
    lod_unit?: string;
    photo?: string;
    [field: string]: unknown;
};

type DrillLogChannel = {
    key: string;
    label: string;
    unit: string;
    type: "numeric" | "categorical";
    support?: "point";
    unit_basis?: string;
    instrument?: string;
    minimum?: number | null;
    maximum?: number | null;
    categories?: (string | number)[];
};

type DrillLogSpan = {
    from_m: number;
    to_m: number;
    points: Vec3[];
    status: string;
    value: number | string | null;
    records: DrillLogRecord[];
};

type DrillLogPoint = {
    depth_m: number | null;
    point: Vec3 | null;
    status: string;
    value: number | string | null;
    records: DrillLogRecord[];
};

/** interval_logs.build_scene_logs, with each hole's display trajectory added by scene_browser. */
type DrillLogData = {
    version: number;
    channels: DrillLogChannel[];
    tracks: {hole_index: number; channel: string; spans: DrillLogSpan[]}[];
    point_tracks?: {hole_index: number; channel: string; points: DrillLogPoint[]}[];
    issues: Record<string, unknown>[];
    paths: Record<string, Vec3[]>;
    path_basis: Record<string, string>;
    unlocated_hole_indices: number[];
    element_tracks?: ElementTrackData[];
    element_scales?: ElementScales | null;
};

/** One instrument's composite over a track interval, as that instrument read it. */
type TrackReading = {
    instrument: string;
    value_ppm: number;
    censored_share: number;
    censored_bound_ppm: number | null;
    coverage: number;
    converted: boolean;
    reason: string;
};

/** A composite of a core pXRF element track (interval_logs.TrackInterval) on the hole's path. */
type TrackSpan = {
    from_m: number;
    to_m: number;
    status: "value" | "below_detection" | "not_converted";
    value_ppm: number | null;
    class_index: number | null;
    instrument: string;
    converted_from: string[];
    converted_share: number;
    coverage: number;
    censored_share: number;
    censored_bound_ppm: number | null;
    readings: TrackReading[];
    points: Vec3[];
};

type ElementTrackData = {hole_index: number; element: string; unit: string; reference: string; spans: TrackSpan[]};

/** drill_pxrf_tracks.scale_record: the fixed element classes the tracks are drawn on. */
type ElementScales = {
    unit: string;
    palette: string;
    style_version: string;
    classes: {label: string; colour: Colour}[];
    elements: {element: string; breaks: number[]; basis: string}[];
    opening: string[];
    maximum_tracks: number;
    not_offered: {element: string; reason: string}[];
    reference: string | null;
    rule: string;
};

/** Where the camera is, for the shaders that size and place drill symbols: the eye and the
    screen's right in displayed metres, metres per pixel at unit distance and the exaggeration. */
type DrillView = {eye: Vec3; right: Vec3; pxm: number; vexag: number};

/** drill_style.drillhole_style: display symbol sizes and colours, never physical dimensions. */
type DrillholeStyle = {
    radius_m: number;
    interval_radius_m: number;
    point_radius_m: number;
    tube_sides: number;
    sphere_theta_resolution: number;
    sphere_phi_resolution: number;
    actual_color: Colour;
    historical_color: Colour;
    trench_color: Colour;
    /** Every proposed hole's colour, whatever its class. */
    planned_color: Colour;
    inactive_color: Colour;
    missing_color: Colour;
    qualified_color: Colour;
    conflict_color: Colour;
    categorical_palette: Colour[];
    categorical_palette_wide: Colour[];
    numeric_palette: Colour[];
    point_palette: Colour[];
    trace_minimum_px: number;
    track_width_m: number;
    track_minimum_px: number;
    trace_halo_color: Colour;
    hatch_color: Colour;
    proposed_best_radius_m: number;
    proposed_target_radius_m: number;
    /** The pixels of the dark casing on each side of a proposed hole's line and sleeves. */
    proposed_casing_px: number;
};

/** Mesh positions, normals and triangle indices before they reach the GPU; a drill symbol's
    ``uvs`` tell the vertex shader how to place it (SceneDrillLogs.GLSL). */
type MeshGeometry = {positions: number[]; normals: number[]; indices: number[]; uvs?: number[]};

/** A drill hole as the page holds it: its record and its display trajectory, if it has one. */
type SceneHole = {
    h: SceneDrillhole;
    z: number;
    d: number | null | undefined;
    e1: number | undefined;
    n1: number | undefined;
    z1: number | undefined;
    kind: string;
    path: Vec3[] | null;
    path_basis: string | null;
};

/** A stretch of drill path to draw, with the hole it belongs to. */
type HoleSegment = {h?: SceneDrillhole; path: Vec3[] | null};

/** A drill symbol as scene_three draws it, in its colour: a tube along the ``paths`` (its
    ``radius``, and the fewest pixels it is drawn across), a core pXRF track's ``shape`` (hatched
    where only an unconverted instrument read it), or the ``point`` a point log's marker stands
    on. */
type DrillMesh = {
    colour: Colour;
    radius?: number;
    minimum_px?: number;
    hatch?: boolean;
    paths?: Vec3[][];
    shape?: MeshGeometry;
    point?: Vec3;
};

type HoleMeshBuilder = (list: HoleSegment[], colour: Colour, radius?: number, minimumPx?: number) => DrillMesh | null;
type RibbonMeshBuilder = (geometry: MeshGeometry, colour: Colour, hatch: boolean) => DrillMesh | null;

/** One measured part of a body, ranked by size for labelling. Only parts whose top and ground
    elevations are recorded are listed. */
type ScenePart = {
    body: number;
    name: string;
    colour: Colour;
    p: SceneBodyPart & {top_elevation_m: number; ground_elevation_m: number};
    size: number;
    major?: boolean;
    arrowOk?: boolean;
};

/** One ring of an outline layer, by the layer's place (``ov``) and its own among the layer's
    rings (``ri``): the details name it ``overlay:<ov>:<ri>``. */
type OverlayFeature = {ov: number; ri: number; feature: OverlayRing};

/** Keep the slab of width ``w`` about the plane through ``c`` square to ``n``: vertical where
    ``nz`` is absent or nought, else the plane dips, ``n`` and ``nz`` its unit normal and ``cz``
    the elevation of ``c`` (scene-relative). */
type ClipSlab = {mode: 1; n: Vec2; c: Vec2; w: number; nz?: number; cz?: number};
/** Cut away everything above ``z``. */
type ClipAbove = {mode: 2; z: number};
type Clip = {mode: 0} | ClipSlab | ClipAbove;

/** A line on the overview map, in world eastings and northings, with its CSS colour and width,
    and whether it is dotted. */
type MinimapLine = {points: number[][]; colour: string; width: number; dotted?: boolean};
/** The camera on the overview map, in world eastings and northings: where it stands, the point
    it looks at and the ground its view takes in. */
type MinimapCamera = {eye: number[]; target: number[]; footprint: number[][]};

/** A row of a feature's details: its label, its value and, for some, a word shown before the
    value as a tag (a deposit body's band of evidence). */
type DetailRow = [label: string, value: unknown, extra?: {tag?: string; swatch?: string}];
type DetailSection = {
    title: string;
    open?: boolean;
    rows?: DetailRow[];
    table?: {columns: [field: string, label: string][]; records: Record<string, unknown>[]};
};
/** What the inspector shows for a picked feature. */
type Details = {
    title: string | undefined;
    subtitle?: string;
    rows: DetailRow[];
    links?: {label: string; url: string}[];
    sections?: DetailSection[];
    /** The feature's identifier, which a button beside its heading copies (a hole's, a trench's,
        a deposit body's). */
    id?: string;
    /** Whether the details carry the standing note that the feature is exploration information,
        not a Mineral Resource (JORC Code 2012): a deposit body's, a shell's and a drill or trench
        design's. */
    exploration?: boolean;
};

/** A drill log interval or point the inspector can pick. */
type DrillPick = {key: string; mesh: DrillMesh | null; hole?: number; unlocated_label?: string; details: () => Details};

/** What the page shows now, read by the inspector each time it picks. */
type InspectionState = {
    visible: Record<number, boolean>;
    geoVisible: boolean[];
    showHoles: boolean;
    /** Whether the hole at an index is shown where the drill holes are (its area's switch). */
    holeShown?: (index: number) => boolean;
    overlayVisible: boolean[];
    /** Whether a feature is drawn as a ghost while another layer is isolated; ghosts are not picked. */
    ghost?: (key: string) => boolean;
};

/** Something the details of a feature offer to do, as a button under their heading. */
type DetailAction = {label: string; run: () => void};

type InspectionOptions = {
    canvas: HTMLCanvasElement;
    scene: SceneDocument;
    /** The shells and deposit bodies, by their index among the scene's bodies, with the box each
        lies in once its geometry is loaded. */
    meshes: {bounds: number[] | null}[];
    geoMeshes: {name: string}[];
    holes: SceneHole[];
    overlays: OverlayFeature[];
    parts: ScenePart[];
    intervals?: DrillPick[];
    /** The dug trenches' channels, by their index among the scene's textured meshes, with
        whether each is shown. */
    trenches?: {index: number; shown: () => boolean}[];
    /** Each magnetic shell's part beyond its depth of investigation, by the shell's index among
        the scene's bodies, with whether it is drawn. */
    beyond?: {body: number; shown: () => boolean}[];
    state: () => InspectionState;
    /** The key of the feature scene_three finds drawn at a point on the screen among those
        ``accept`` takes (SceneEngineApi.pick). */
    pick: (x: number, y: number, accept?: (key: string) => boolean) => string | null;
    sidebar?: HTMLElement;
    active?: () => boolean;
    onOpen?: () => void;
    onClose?: () => void;
    /** What a feature's details offer to do, by its key. */
    actions?: (key: string) => DetailAction[];
    /** The key of the part of a clicked feature under the pointer (a piece of a shell's drawn
        solid, ``piece:<shell>:<piece>``), where the page can find one; null opens the feature. */
    narrow?: (key: string, clientX: number, clientY: number) => string | null;
};

/** An embedded image as a data URI, vector rings, a layer's geometry, a ground image's values or
    a 3-D model's cells. */
type SceneAssetPayload = string | OverlayRing[] | SceneLayerGeometry | SceneValueGrid | SceneModelCellsRecord;

declare var SceneAssets: {
    /** ``T`` is the payload the reference's kind declares: a data URI for ``raster_image``,
        rings for ``vector_rings``, the geometry fields for ``layer_geometry``, a ground image's
        values for ``value_grid``, a model's cells for ``model_cells``. An inline value resolves
        as it is. */
    load<T extends SceneAssetPayload = SceneAssetPayload>(value: string | OverlayRing[] | SceneAssetReference): Promise<T>;
    receive(payloadHash: unknown, jsonText: unknown): void;
};

/** What a drawing engine found under a point on the screen: the layer's key, as the details
    name it (``body:<i>``, ``beyond:<i>``, ``hole:<i>``, ``overlay:<i>:<ring>``, ``ground``), the
    triangle of the layer's drawn surface it struck (-1 for an outline or a hole's trace, which
    are found by their distance on the screen) and the point, east, north and RL in true metres
    from the scene's origin. */
type ScenePick = {key: string; triangle: number; point: Vec3};

/** Whether a layer's geometry is on the graphics card (ready), still in its file beside the page
    (idle), on its way (loading), or could not be loaded or verified (error). */
type GeometryState = 'ready' | 'idle' | 'loading' | 'error';

/** An image of bytes, four to a pixel, row by row. */
type ByteImage = {width: number; height: number; data: Uint8Array};

/** The ground left out over the trenches shown, and their lines (scene_page trenchCutOf): the
    textures TRENCH_CUT_GLSL reads the trenches' legs from and its numbers (``grid``, ``size``
    and ``rows``, its cutGrid, cutSize and cutRows), ``textures`` null where no trench opens the
    ground; and the lines on the drawn ground (SceneLines), their points in the scene's
    coordinates, each at a weight of SceneLines.WEIGHTS, dashed or not, with its marks: each rim
    round an opening, each trench's line by its dug pieces with its benches and pits marked, and
    the stretches where it opens a deposit body; ``far`` leaves a trench's line and stretches out
    close up, where its channel spans ``px`` pixels or more (its half width ``metres``). */
type TrenchCut = {
    textures: {cells: ByteImage; list: ByteImage; segs: ByteImage} | null;
    grid: number[];
    size: number[];
    rows: number;
    lines: {paths: number[][][]; colour: Colour; weight: 'track' | 'survey' | 'sleeve'; dashed?: boolean; key?: string;
        marks?: {at: number[]; toward: number[]; kind: 'tick' | 'square'; length: number}[]; far?: {metres: number; px: number}}[];
};

/** The camera of one frame as the page works it out (SceneCamera): its view and projection
    matrices, column by column, for scene-relative positions with heights multiplied by the
    vertical exaggeration; the eye and the view's right in those coordinates; the metres a pixel
    spans one metre from the eye; the camera's distance from the point it turns about, in true
    metres; and the canvas's size in CSS pixels. */
type SceneCameraFrame = {
    view: ArrayLike<number>;
    projection: ArrayLike<number>;
    near: number;
    far: number;
    eye: Vec3;
    right: Vec3;
    pxm: number;
    vexag: number;
    distance: number;
    width: number;
    height: number;
};

/** What a snapshot's band, north arrow, scale bar and legend say (SceneSnapshot): the title and
    the facts line in the page's language, the north arrow's letter and its turn in radians, the
    scale bar's length in CSS pixels and its words, each shell shown (its colour, 0 to 255,
    whether it is striped, and its name) and the row of the parts drawn dotted below the depth of
    investigation, null where none is. */
type SceneSnapshotState = {
    title: string;
    facts: string;
    north: string;
    compass: number;
    scale: {px: number; label: string} | null;
};

/** How the page talks to scene_three, which draws it: which layers are shown, what lies under a
    point, the camera, and drawing a frame. A layer's key is its details' key, or
    ``ground`` (the terrain), ``ground:<i>`` (the ground image the terrain carries), ``shade``
    (the ground shaded by the light, image and all, in place of its relief alone),
    ``overlay:<i>`` (an outline layer), ``boundary`` (the licence boundary), ``edges:<i>`` (a
    solid's feature outlines), ``textured:<i>`` (a section, a layer of sample markers or a
    trench), ``logs`` (the drill logs and core pXRF tracks of the holes shown),
    ``crossing:<i>`` (a hole's stretch inside a deposit body), ``geology:<i>`` (a geological
    surface), ``grid`` (the ground grid and its RL post), ``floor`` (the floor and the box's
    upright edges), ``arrows`` (the MVI directions) and ``dropper:<i>`` (a part's depth-to-top
    dropper). */
type SceneEngineApi = {
    show(key: string, on: boolean): void;
    /** The surface a layer draws changed at the page (a shell's small pieces left out or put
        back): the engine reads it again. */
    reshape(key: string): void;
    /** A body or a geological surface drawn see-through at ``alpha`` below 1 (the shells'
        opacity, isolation's ghosts), or the ground laid over what lies beneath it at ``alpha``; 1
        draws it solid. A see-through body's rims are firmer where the reader asks (SceneLook's
        rim) unless ``firm`` is false: an isolation's ghost is as faint at its rims as across its
        faces, its GHOST_ALPHA a surface whichever way it turns. */
    opacity(key: string, alpha: number, firm?: boolean): void;
    /** A body filled in ``colour`` (a deposit body in its quantity's colour, or in its leading
        deposit model's while the reader colours the bodies by deposit model). */
    colour(key: string, colour: Colour): void;
    pick(x: number, y: number, accept?: (key: string) => boolean): ScenePick | null;
    setCamera(frame: SceneCameraFrame): void;
    redraw(): void;
    /** Row ``row`` (from the top) of the frame cut into ``k`` by ``k`` tiles, each drawn on the
        canvas in turn and ``copy(column)`` called while it is there: the frame ``k`` times as
        large, a canvas at a time (SceneSnapshot). */
    tileRow(row: number, k: number, copy: (column: number) => void): void;
    /** The feature whose details are open, outlined on the screen; null for none. */
    outline(key: string | null): void;
    /** Where a layer's geometry or image is (``body:<i>``, ``textured:<i>``, ``ground:<i>``): a
        layer whose load failed is loaded again when it is next shown after being switched off. */
    state(key: string): GeometryState;
    /** The slice (SceneTools: a vertical slab, or everything above an elevation cut away), which
        nothing beyond is drawn or picked through. */
    clip(clip: Clip): void;
    /** The measured line between its two points (scene-relative, in true metres), drawn through
        whatever lies in front of it; null for none. */
    measure(points: Vec3[] | null): void;
    /** Where the straight line from ``start`` along ``along`` (absolute, in true metres) meets
        the surface of each shell, deposit body and part beyond the depth of investigation shown:
        each one's key and the distance from ``start`` of every crossing of the whole line beyond
        it, nearest first; and the keys of those shown whose surface is still loading. */
    cross(start: Vec3, along: Vec3): {hits: {key: string; distances: number[]}[]; pending: string[]};
    /** The holes sketched in the view (SceneSketch), drawn until the next call; none for none. */
    sketch(drawings: SketchDrawing[]): void;
};

/** A hole sketched in the view as the engine draws it (SceneSketch): its straight path from collar
    to toe, the pieces of it its dashes are drawn over and its stretches inside the shells and
    bodies shown, each a pair of points (absolute, in true metres), and whether it is the hole
    being edited. */
type SketchDrawing = {path: Vec3[]; dashes: Vec3[][]; sleeves: Vec3[][]; current: boolean};

/** Lines of the view's frame as the page lays them: its points in pairs (east, north and RL in
    the scene's coordinates), and their colour and opacity. */
type FrameLines = {points: ArrayLike<number>; colour: Colour; alpha: number};

/** The fixed colours the view draws in (color_ramps.scene_style, which every page carries in
    its ``scene-style`` element), each red, green and blue from 0 to 1: the glow of a
    deposit-hypothesis body and its halo, the terrain's relief where the ground has no image, the
    mark round the feature whose details are open (a dark rim and a light line outside it), the
    licence boundary, the measured line, an outline whose class has no colour, and the backdrop's
    gradient from its top to its foot. */
type SceneStyle = {
    glow: Colour; relief: Colour; selection_rim: Colour; selection_line: Colour; boundary: Colour;
    measure: Colour; outline_fallback: Colour; backdrop_top: Colour; backdrop_bottom: Colour;
    /** A section's line of the depth of investigation (color_ramps.DOI_LINE_COLOUR). */
    doi_line: Colour;
};

/** What the page gives the three.js engine (scene_three.ts): the scene, and the page's readers
    of its encodings, its ground and how it styles each layer, so the layer tree, the legend and
    the drawing follow one reading of the document. */
type ThreeEngineOptions = {
    canvas: HTMLCanvasElement;
    /** The canvas's WebGL 2 context (SceneThree.context), which three.js draws with. */
    context: WebGL2RenderingContext;
    scene: SceneDocument;
    holes: SceneHole[];
    drillStyle: DrillholeStyle;
    /** A mesh record's vertices in the scene's coordinates, and its triangles, read with
        meshoptimizer's decoder once ``decoderReady`` has settled: a surface written into the page
        waits for it as one in a file beside the page waits for its file. */
    vertices: (record: SceneMeshRecord) => Float64Array;
    faces: (record: SceneMeshRecord) => Uint32Array;
    decoderReady: Promise<void>;
    /** The triangles of a shell's surface the page draws: its small pieces left out while the
        page leaves them out (``cell`` its model's display cell). */
    drawnFaces: (vertices: Float64Array, faces: Uint32Array, cell: number | undefined) => Uint32Array;
    /** The page's ground mesh: its nodes across and up, which of its cells the terrain covers,
        and its nodes (east, north and RL, row by row from the south) with their normals, read
        when the ground is first drawn; null without terrain. */
    ground: {nx: number; ny: number; supported: Uint8Array; nodes: () => {positions: Float64Array; normals: Float32Array}} | null;
    /** The ground's RL without terrain (the page's surface_elevation_m): a ground image then lies
        flat over its extent there, and with no image chosen no ground is drawn. */
    flat: number;
    /** The surfaces the ground draws from their values, with their contours (SceneValueDrape.create). */
    valueDrape: ReturnType<typeof SceneValueDrape.create>;
    /** The lines of the view's frame: the ground grid with its RL post, the floor with the box's
        upright edges, the MVI arrows, and the depth-to-top droppers, one pair of points each. */
    lines: {grid: FrameLines | null; floor: FrameLines | null; arrows: FrameLines | null; droppers: FrameLines | null};
    /** The relief's share of light on a slope turned away, and its sun (the page's
        GROUND_SHADOW and GROUND_SUN); its colour is the scene style's ``relief``. */
    relief: {shadow: number; sun: Vec3};
    /** The fixed colours the view draws in. */
    style: SceneStyle;
    /** The ground's height at an easting and northing (terrainZ), which picking reads. */
    groundZ: (east: number, north: number) => number;
    /** Points of a line (easting, northing) laid on the ground the page draws, ``lift`` metres
        above it, with a point at every crossing of an edge of its triangles (scene_page drape). */
    drape: (points: number[][], lift: number) => number[][];
    /** A deposit body's glow, 0 for none. */
    glow: (body: number) => number;
    /** The page's GLSL for a shell's part beyond its depth of investigation dotted
        (STIPPLE_GLSL, STIPPLE_PX); and the glow's halo (HALO_PX, HALO_ALPHA, and
        HALO_FADE_GLSL's ``haloFade``). */
    stipple: {glsl: string; px: number};
    halo: {px: number; alpha: number; glsl: string};
    /** The steps of the depth buffer a body, and a shell's part beyond its depth of
        investigation, is drawn behind the others by its rank (scene_page behind), so coincident
        faces of nested shells show in the page's order. */
    rank: {body: (body: number) => number; beyond: (body: number) => number};
    /** A shell's drawn surface is in place: its box (west, south, low, east, north, high) and
        the record it was drawn from (its solid, or its own surface where that is the solid). */
    installed: (body: number, bounds: number[] | null, source: SceneMeshRecord) => void;
    /** The page's reading of its textured layers (sections, sample markers, trenches): a
        record's texture coordinates, a marker layer's offsets of its vertices from their markers'
        centres (scene_page markerOffsets), the GLSL that grows the markers far off (MARKER_GLSL,
        with MARKER_PX), and whether the sections are drawn on their own stretch. */
    textured: {uvs: (record: SceneMeshRecord & {uv?: string}) => Float32Array; markerOffsets: (vertices: ArrayLike<number>) => Float32Array; markerGlsl: string; markerPx: number; stretched: () => boolean};
    /** The trenches' cut in the ground (TRENCH_CUT_GLSL) and their rims, for the trenches shown
        (their indices among the textured layers), laid in textures of at most ``most`` texels a
        side. */
    trenches: {glsl: string; cut: (shown: number[], most: number) => TrenchCut};
    /** The drill logs and core pXRF tracks the page holds now (SceneDrillLogs), drawn and picked,
        and the holes' stretches inside the deposit bodies, by their place in ``crossing:<i>``. */
    logs: () => {meshes: (DrillMesh | null)[]; picks: DrillPick[]};
    crossings: (DrillMesh | null)[];
    /** Geometry or an image arrived after it was asked for: the page draws again. */
    changed: () => void;
};
