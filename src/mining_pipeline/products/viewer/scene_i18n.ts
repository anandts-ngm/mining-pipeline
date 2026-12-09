// scene_i18n.js is generated from scene_i18n.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The page's words in English or Mongolian. Data names (hole, line and run ids, band names, element
   symbols, file names, numbers and the units stated with them) stay as recorded; the page's own
   words, the words the pipeline writes into the page and the project's names (from the scene's
   translations) change. */
const SceneI18n = (() => {
    // The page's words, and the sentences it composes around numbers and names: in those a {0},
    // {1} stands for the value ``format`` puts there, in the order it is given.
    const MN: Record<string, string> = {
        // Toolbar and panels
        'Go to': 'Очих', 'Plan': 'План', '3-D': '3D',
        'Change licence': 'Тусгай зөвшөөрөл солих',
        // The load bar (scene_loading.ts)
        'Opening {0}…': '{0} нээгдэж байна…', 'Opening the view…': 'Харагдацыг нээж байна…',
        'Preparing the view…': 'Харагдацыг бэлтгэж байна…', 'Cancel': 'Цуцлах',
        'The view could not be opened: {0}': 'Харагдацыг нээж чадсангүй: {0}',
        'Documents': 'Баримт бичиг', 'QGIS project': 'QGIS төсөл',
        "The licence's QGIS project to download and its reports to read": 'Тусгай зөвшөөрлийн QGIS төслийг татаж авах, тайлангуудыг нээж унших',
        'All documents, with their checksums': 'Бүх баримт бичиг, хяналтын нийлбэрийн хамт',
        // Groups `site documents` files a licence's documents in (site_documents.GROUPS), which the
        // Documents panel names its tabs by; the others (QGIS project, Geology, Geochemistry, Remote
        // sensing, Drilling, Other) are words the view already has.
        'Magnetics': 'Соронзон хайгуул', 'IP': 'Өдөөгдсөн туйлшрал (ӨТ)', 'Targeting': 'Хайгуулын зорилт',
        'Trenching': 'Суваг',
        'Plan view, north up': 'Дээрээс харах, хойд зүг дээш', 'Look north': 'Хойд зүг рүү харах',
        'Look south': 'Өмнөд зүг рүү харах', 'Look east': 'Зүүн зүг рүү харах', 'Look west': 'Баруун зүг рүү харах',
        'Oblique view': 'Ташуу харагдац', 'Reset': 'Анхны', 'Back to the opening view': 'Анхны харагдац руу буцах',
        'Slice': 'Огтлол', 'Measure': 'Хэмжих', 'Snapshot': 'Зураг авах', 'About': 'Мэдээлэл',
        'A section at any angle, a horizontal cut, or a 3-D model drawn on either or a depth below the ground':
            'Дурын өнцгийн огтлол, хэвтээ огтлол, эсвэл 3D загварыг тэдгээрийн аль нэг дээр эсвэл газраас доош тодорхой гүнд зурах',
        "A 3-D model's cells at or above a cutoff": '3D загварын хязгаарын утгад хүрсэн буюу түүнээс дээш нүднүүд',
        'Distance, azimuth and plunge between two points': 'Хоёр цэгийн хоорондох зай, азимут, уналт',
        'Show the page in English': 'Хуудсыг англи хэлээр харуулах', 'Show the page in Mongolian': 'Хуудсыг монгол хэлээр харуулах',
        'North arrow': 'Хойд зүгийн сум', 'Feature details': 'Объектын дэлгэрэнгүй', 'Back to overview': 'Тойм руу буцах',
        'Save the view as a PNG image with its title, scale and north arrow': 'Харагдацыг гарчиг, масштаб, хойд зүгийн сумтай PNG зураг болгон хадгалах',
        'Close': 'Хаах', 'Back': 'Буцах',
        'Legend': 'Тэмдэглэгээ', 'About this view': 'Энэ харагдацын тухай', 'Notes': 'Тэмдэглэл', 'Controls': 'Удирдлага',
        // The action bar (scene_panels.ts) and the panel it opens
        'Panels': 'Самбарууд', 'Layers': 'Давхаргууд', 'Details': 'Дэлгэрэнгүй', 'Close the panel': 'Самбарыг хаах',
        'No layer shown has a legend.': 'Харуулж буй давхаргуудад тэмдэглэгээ байхгүй.',
        'One layer shown lies outside the view and is not listed.': 'Харуулж буй нэг давхарга харагдацаас гадуур байгаа тул жагсаагүй.',
        '{0} layers shown lie outside the view and are not listed.': 'Харуулж буй {0} давхарга харагдацаас гадуур байгаа тул жагсаагүй.',
        // What the status bar reads under the pointer (scene_probe.ts), 2 December 2026; drafts.
        'Terrain': 'Газрын гадарга', 'image': 'зураг', 'no value here': 'энд утга алга', 'reading…': 'уншиж байна…',
        'its values could not be read': 'утгыг нь уншиж чадсангүй',
        '{0} m below ground': 'газраас {0} m доош', '{0} m above ground': 'газраас {0} m дээш', 'at the ground': 'газрын гадарга дээр',
        // The toolbar's search box (scene_search.ts), 2 December 2026; drafts.
        'Search the view': 'Харагдацаас хайх', 'Find a hole, trench, body or line': 'Цооног, суваг, биет эсвэл шугам хайх',
        'Matches': 'Олдсон зүйлс', 'No feature matches': 'Тохирох объект алга', 'IP line': 'ӨТ шугам', 'Section': 'Огтлол',
        // The legend's entries as switches (scene_legend.ts), 2 December 2026; drafts.
        'A press on an entry hides its layers; another shows them again.': 'Тэмдэглэгээн дээр дарвал түүний давхаргууд нуугдана; дахин дарвал буцаж харагдана.',
        'Show the hidden entries ({0})': 'Нуусан тэмдэглэгээнүүдийг харуулах ({0})',
        // The hover cards (scene_hover.ts), 2 December 2026; drafts.
        'Rest the pointer on a hole, trench, body or line for a card of its name and key values; its details, which the layer tree also opens, hold the same and more.':
            'Цооног, суваг, биет эсвэл шугам дээр заагчийг түр байлгавал нэр ба гол утгуудыг нь харуулсан карт гарна; давхаргын модноос мөн нээгддэг дэлгэрэнгүй нь үүнийг болон илүүг агуулна.',
        // A link to the view (scene_link.ts), 2 December 2026; drafts.
        'Copy a link to this view': 'Энэ харагдацын холбоосыг хуулах', 'Link copied': 'Холбоосыг хуулсан',
        'Keyboard shortcuts': 'Гарын товчлол', '? lists the keyboard shortcuts.': '? товч гарын товчлолуудыг жагсаана.',
        'Anywhere in the view': 'Харагдацын хаана ч', 'The strip of panels': 'Самбаруудын зурвас', 'The layer tree': 'Давхаргын мод',
        'The search box': 'Хайлтын нүд', 'The legend': 'Тэмдэглэгээ',
        'Show the keyboard shortcuts': 'Гарын товчлолыг харуулах', 'Show or hide the panel': 'Самбарыг харуулах эсвэл нуух',
        'Close the details, the menu or the isolation, or clear the measured points': 'Дэлгэрэнгүй, цэс эсвэл тусгаарлалтыг хаах, эсвэл хэмжсэн цэгүүдийг арилгах',
        'Move to the next or last panel': 'Дараагийн эсвэл өмнөх самбар руу шилжих', 'Move to the first or last panel': 'Эхний эсвэл сүүлийн самбар руу шилжих',
        'Open or close the panel': 'Самбарыг нээх эсвэл хаах',
        'Move to the next or last heading or control shown': 'Харагдаж буй дараагийн эсвэл өмнөх гарчиг, удирдлага руу шилжих',
        'Open a group, or move into it': 'Бүлгийг нээх, эсвэл дотор нь орох', 'Fold a group, or move out to its heading': 'Бүлгийг хураах, эсвэл гарчиг руу нь гарах',
        'Tick or untick': 'Сонгох эсвэл сонголтыг цуцлах', 'Clear the filter': 'Шүүлтүүрийг цэвэрлэх',
        'Mark the next or last match': 'Дараагийн эсвэл өмнөх илэрцийг тэмдэглэх', 'Show the marked match': 'Тэмдэглэсэн илэрцийг харуулах',
        'Close the list, then empty the box': 'Жагсаалтыг хааж, дараа нь нүдийг хоослох',
        'Hide or show the layers of the entry': 'Тэмдэглэгээний давхаргуудыг нуух эсвэл харуулах',
        'Space': 'Зай',
        // Linked views (SceneLinkedViews), 8 December 2026
        "Link views: views of this coordinate system open in this browser follow one another's camera": 'Харагдацуудыг холбох: энэ браузерт нээлттэй, ижил координатын системтэй харагдацууд бие биеийнхээ камерыг дагана',
        "Views linked: the views of this coordinate system open in this browser with Link views pressed follow one another's camera": 'Харагдацууд холбогдсон: энэ браузерт нээлттэй, ижил координатын системтэй, холбох товч дарагдсан харагдацууд бие биеийнхээ камерыг дагана',
        'Views unlinked': 'Харагдацуудын холбоог салгасан',
        // The snapshot at the screen's size or larger, for print (SceneSnapshot), 8 December 2026
        'Save a larger snapshot, for print': 'Хэвлэхэд зориулж том зураг хадгалах', 'Drawing the snapshot at {0}×': 'Зургийг {0}× хэмжээгээр зурж байна',
        '{0}× · {1} × {2} px': '{0}× · {1} × {2} пиксел', '{0} at {1} dpi': '{0}, {1} dpi', 'The snapshot could not be saved: {0}': 'Зургийг хадгалж чадсангүй: {0}',
        // A printed legend's last line where its rows find no room (SceneSnapshot)
        '… and {0} more': '… бас {0}',
        'Snapshot saved': 'Зургийг хадгалсан', 'Copied {0}': '{0}-г хуулсан', 'It could not be copied: select it instead': 'Хуулж чадсангүй: сонгож хуулна уу',
        'Copy the identifier': 'Дугаарыг хуулах', 'Copy the coordinate': 'Координатыг хуулах',
        'Exploration information, not a Mineral Resource': 'Хайгуулын мэдээлэл; ашигт малтмалын баялаг (Mineral Resource) биш',
        "The link could not be copied: copy the page's address instead": 'Холбоосыг хуулж чадсангүй: хуудасны хаягийг хуулна уу',
        "The page's address records the view (the camera, the vertical exaggeration, the language, the panel open, the ground image and the layers shown), so a copy of it, or Copy link, opens the same view on another reader's page; it follows the view as it changes without adding to the browser's history.":
            'Хуудасны хаяг харагдацыг (камер, босоо томруулалт, хэл, нээлттэй самбар, газрын зураг ба харуулж буй давхаргууд) бичдэг тул түүний хуулбар буюу Холбоос хуулах товч өөр уншигчийн хуудсанд ижил харагдацыг нээнэ; хаяг нь харагдац өөрчлөгдөхөд дагаж өөрчлөгдөх боловч хөтчийн түүхэнд нэмэгддэггүй.',
        "The status bar names what is drawn nearest the eye under the pointer. Of a ground image of data that carries its cells' values (a satellite index) it gives the value of the cell holding the point, to within half the step the values are stored in; of a surface drawn between its cells' centres (a magnetic grid, a zonation surface, a deposit map) the value drawn at the point, interpolated between the four centres around it as it is coloured, then in brackets the value of the cell holding it; of a class image the class its colour keys; of a shell its quantity and level. A picture, a colour composite, a section and a sample layer carry only their colours on the page, so the bar names them as an image.":
            'Төлөвийн мөр заагчийн доор нүдэнд хамгийн ойр зурагдсан зүйлийг нэрлэнэ. Нүднийхээ утгыг агуулсан өгөгдлийн газрын зургийн (хиймэл дагуулын индекс) хувьд цэгийг агуулсан нүдний утгыг, утгыг хадгалсан алхмын хагасын нарийвчлалтай өгнө; нүдний төвүүдийн хооронд зурагдсан гадаргын (соронзон орны тор, зонал гадарга, ордын зураг) хувьд цэгийн эргэн тойрны дөрвөн төвийн хооронд өнгөлөгддөг шигээ интерполяцласан, тухайн цэгт зурагдсан утгыг, дараа нь хаалтанд цэгийг агуулсан нүдний утгыг; ангиллын зургийн хувьд өнгөний заасан ангиллыг; биетийн хувьд түүний хэмжигдэхүүн ба түвшинг. Бодит зураг, өнгөт нийлмэл зураг, огтлол ба дээжийн давхарга хуудсанд зөвхөн өнгөө агуулдаг тул мөр тэдгээрийг зураг гэж нэрлэнэ.',
        'Left-drag: rotate | Right-drag / Shift-drag / middle-drag: pan | Wheel: zoom | R: reset view | H: panels':
            'Зүүн товч чирэх: эргүүлэх | Баруун товч / Shift / дунд товч чирэх: шилжүүлэх | Дугуй: томруулах | R: анхны харагдац | H: самбар',
        'Click a feature for its details. Esc returns to the overview.': 'Дэлгэрэнгүйг харахын тулд объект дээр дарна уу. Esc товч тоймд буцаана.',
        'Icons and interface colours: Blueprint, by Palantir Technologies, under the Apache License 2.0.':
            'Дүрс тэмдэг ба интерфейсийн өнгө: Palantir Technologies-ийн Blueprint, Apache 2.0 лицензээр.',
        'Run': 'Ажиллагаа', 'Illustrative local hole log': 'Цооногийн бүртгэлийн жишээ (дотоод координат)',
        'DC/IP inversion 3-D scene': 'ӨТ урвуу бодлогын 3D харагдац', 'Magnetic inversion 3-D scene': 'Соронзон урвуу бодлогын 3D харагдац',
        'This view needs WebGL 2, which this browser does not offer. Open it in a current Chrome, Edge, Firefox or Safari.': 'Энэ харагдацад WebGL 2 шаардлагатай боловч энэ хөтөч үүнийг дэмждэггүй. Chrome, Edge, Firefox эсвэл Safari-ийн шинэ хувилбараар нээнэ үү.',
        'This view needs WebAssembly, which this browser has switched off (Lockdown Mode on an iPhone, iPad or Mac does). Open it where WebAssembly is on.': 'Энэ харагдацад WebAssembly шаардлагатай боловч энэ хөтөч үүнийг унтраасан байна (iPhone, iPad, Mac-ийн Lockdown Mode үүнийг унтраадаг). WebAssembly асаалттай хөтчөөр нээнэ үү.',
        'The graphics context was lost. The view will recover when the device is available.': 'Графикийн холболт тасарлаа. Төхөөрөмж бэлэн болмогц харагдац сэргэнэ.',
        'Opaque surfaces: this device does not support blended transparency.': 'Тунгалаг бус гадарга: энэ төхөөрөмж хольсон тунгалаг байдлыг дэмждэггүй.',
        // Layer tree
        'Residual total magnetic intensity (nT)': 'Үлдэгдэл бүрэн соронзон орон (nT)', 'Reduced to the pole (nT)': 'Туйлд шилжүүлсэн орон (nT)',
        'First vertical derivative (nT/m)': 'Босоо 1-р уламжлал (nT/m)', 'Tilt derivative (degrees)': 'Хазайлтын уламжлал (градус)',
        'Analytic signal amplitude (nT/m)': 'Аналитик сигналын далайц (nT/m)', 'walking survey': 'явган зураглал', 'flown survey': 'агаарын зураглал',
        'merged field': 'нэгтгэсэн орон', 'merged flown and walking field': 'агаарын ба явган зураглалын нэгтгэсэн орон',
        'merged field of the flown blocks': 'агаарын блокуудын нэгтгэсэн орон', 'degrees': 'градус', 'reflectance': 'ойлтын коэффициент', 'gamma': 'гамма',
        'Drilling': 'Өрөмдлөг', 'Drill holes': 'Өрмийн цооног', 'recorded': 'бүртгэгдсэн', 'proposed': 'төлөвлөсөн',
        'Label historical holes': 'Түүхэн цооногийн нэрийг харуулах', 'Historical trenches': 'Түүхэн суваг',
        'Geophysics': 'Геофизик', '3-D models': '3D загвар',
        'within the depth of investigation': 'судалгааны гүнд', 'Table of shell parts': 'Биетийн хэсгүүдийн хүснэгт',
        'Sections': 'Огтлол', 'Geochemistry': 'Геохими', 'Maps and remote sensing': 'Зураг ба зайнаас тандан судлал',
        'Ground image': 'Газрын зураг', 'Ground opacity': 'Газрын тод байдал', 'None': 'Байхгүй',
        'Base map': 'Суурь зураг', 'Magnetic maps': 'Соронзон зураг', 'Remote sensing': 'Зайнаас тандан судлал',
        'Areas and lines': 'Талбай ба шугам', 'Areas': 'Талбайнууд', 'IP lines': 'ӨТ шугамууд',
        'Licence boundary': 'Тусгай зөвшөөрлийн хил', 'Licence-wide': 'Тусгай зөвшөөрлийн хэмжээнд', 'Display': 'Харагдац',
        'Vertical exaggeration': 'Босоо томруулалт', 'Shell opacity': 'Биетийн тод байдал',
        'Shade drapes by terrain': 'Газрын зургийг рельефээр сүүдэрлэх',
        'Ground grid and coordinates': 'Газрын тор ба координат', 'Floor': 'Ёроол',
        'Depth-to-top droppers': 'Оройн гүний шугам',
        'MVI directions': 'MVI чиглэл', 'below ground': 'газраас доош', 'Geology layers': 'Геологийн давхарга', 'Other': 'Бусад',
        'Geology': 'Геологи', 'LOCAL metres': 'ДОТООД метр', 'no geospatial alignment': 'газарзүйн уялдаагүй',
        'Relative origin grid (not ground)': 'Харьцангуй эхлэлийн тор (газар биш)',
        'No display trajectory: collar or trajectory coordinates are incomplete. Inspect source records:':
            'Харуулах замнал алга: амсар эсвэл замналын координат дутуу. Эх бичлэгийг шалгах:',
        'top {0} m below ground': 'орой газраас доош {0} m', 'within DOI {0}%': 'судалгааны гүнд {0}%',
        'within sensitivity DOI {0}%': 'мэдрэмжийн судалгааны гүнд {0}%',
        'No supported local terrain overlaps this raster. Inspect its full native extent in QGIS or the native viewer.':
            'Энэ растертай давхцах дэмжигдсэн газрын гадарга алга. Бүрэн хүрээг нь QGIS эсвэл үндсэн харагчаар шалгана уу.',
        'Loading draped image…': 'Газрын зургийг ачаалж байна…',
        'The selected draped image could not be displayed. Select it again to retry.': 'Сонгосон газрын зургийг харуулж чадсангүй. Дахин оролдохын тулд дахин сонгоно уу.',
        'Loading selected context…': 'Сонгосон давхаргыг ачаалж байна…',
        'The selected context could not be loaded or verified. Toggle it off and on to retry.': 'Сонгосон давхаргыг ачаалж эсвэл шалгаж чадсангүй. Дахин оролдохын тулд унтрааж асаана уу.',
        'Loading the layers switched on…': 'Асаасан давхаргуудыг ачаалж байна…',
        'A layer switched on could not be loaded or verified. Switch it off and on to retry.': 'Асаасан давхаргыг ачаалж эсвэл шалгаж чадсангүй. Дахин оролдохын тулд унтрааж асаана уу.',
        // Models
        'Magnetic susceptibility': 'Соронзон мэдрэх чадвар', 'Magnetisation amplitude (MVI)': 'Соронзлолын далайц (MVI)',
        'Chargeability': 'Цэнэгжих чадвар', 'Resistivity': 'Хувийн цахилгаан эсэргүүцэл',
        'Conductivity': 'Цахилгаан дамжуулах чанар',
        'chargeable threshold': 'цэнэглэгдэлтийн босго', 'fixed cutoff': 'тогтмол босго',
        'airborne magnetics': 'агаарын соронзон хайгуул', 'ground magnetics': 'явган соронзон хайгуул',
        'magnetics': 'соронзон хайгуул', '3-D IP': '3D ӨТ',
        '3-D IP conductors': '3D ӨТ: дамжуулагч биетүүд', '3-D IP resistors': '3D ӨТ: эсэргүүцэл ихтэй биетүүд',
        '3-D IP chargeable ground by resistivity': '3D ӨТ: цэнэглэгдэх бүс, эсэргүүцлээр ангилсан',
        'Chargeable, conductive': 'Цэнэглэгдэх, дамжуулагч', 'Chargeable, resistive': 'Цэнэглэгдэх, эсэргүүцэл ихтэй',
        'IP sections: chargeability': 'ӨТ огтлол: цэнэгжих чадвар', 'IP sections: resistivity': 'ӨТ огтлол: хувийн эсэргүүцэл',
        'Terrain hillshade (sun 315/45)': 'Рельефийн сүүдэрлэлт (нар 315/45)', 'Residual magnetic field': 'Үлдэгдэл соронзон орон',
        // Ground labels and the floor
        'ground surface ({0}-{1} m)': 'газрын гадарга ({0}-{1} m)', 'ground {0} m': 'газар {0} m',
        'Relative origin plane — not observed ground': 'Харьцангуй эхлэлийн хавтгай — ажигласан газар биш',
        "A level floor at RL {0} under everything drawn. Each body is contoured down to its own model's core depth ({1} m below ground for this view's magnetic models); a part whose base is flat there was cut by that limit, not by geology.":
            'Бүх зурагласан зүйлийн доор {0} өндөрт хэвтээ ёроол. Биет бүрийг өөрийн загварын цөмийн гүн хүртэл контурласан (энэ харагдацын соронзон загваруудад газраас доош {1} m); тэнд ёроол нь хавтгай болсон хэсгийг геологи биш, энэ хязгаар таслав.',
        "A level floor at RL {0} under everything drawn. Each body is contoured down to its own model's core depth; a part whose base is flat there was cut by that limit, not by geology.":
            'Бүх зурагласан зүйлийн доор {0} өндөрт хэвтээ ёроол. Биет бүрийг өөрийн загварын цөмийн гүн хүртэл контурласан; тэнд ёроол нь хавтгай болсон хэсгийг геологи биш, энэ хязгаар таслав.',
        // Legends
        '{0} to {1} {2}': '{0}–{1} {2}', 'low to high, each on its own stretch': 'багаас их рүү, тус бүр өөрийн сунгалттай',
        'linear': 'шугаман', 'log': 'логарифм', 'symmetric': 'тэгш хэмтэй', 'centred': 'төвлөрсөн', 'cyclic': 'үечилсэн',
        '{0} scale': '{0} шкал', 'linear scale': 'шугаман шкал', 'centre 0': 'төв 0',
        'illumination': 'гэрэлтүүлэг', 'score': 'оноо', 'ratio': 'харьцаа', 'probability': 'магадлал', 'fraction of sill': 'хязгаарын хэсэг',
        'RGB source bands {0} | separate display stretches': 'RGB эх сувгууд {0} | тус тусдаа сунгалттай',
        'Classes (colour standard {0})': 'Ангиллууд (өнгөний стандарт {0})',
        'Palette: {0} (colour standard {1})': 'Өнгөний шкал: {0} (өнгөний стандарт {1})', 'Palette: {0}': 'Өнгөний шкал: {0}',
        'Source, bands and qualification': 'Эх сурвалж, сувгууд ба үнэлгээ',
        'Contours on the ground image': 'Газрын зураг дээрх контур',
        'Contours every {0}, every {1} heavier': 'Контур {0} тутамд, {1} тутамд бүдүүн',
        'dashed below {0}': '{0}-аас доош тасархай', 'dashed': 'тасархай',
        'beyond the colour stretch every {0}': 'өнгөний сунгалтаас гадна {0} тутамд',
        'Contours at {0}': 'Контурын түвшнүүд: {0}',
        '(cell value {0})': '(нүдний утга {0})',
        'DC/IP line': 'ӨТ шугам', 'trench': 'суваг', 'silica trend axis': 'цахиуржилтын чиглэлийн тэнхлэг',
        'no indicator observes any group': 'аль ч бүлгийг ажиглах үзүүлэлт алга', 'observed, not anomalous': 'ажиглагдсан, аномальгүй',
        'anomalous': 'аномальтай', 'no indicator': 'үзүүлэлт алга',
        'Units as the map delivers them.': 'Нэгжүүд нь зургийн өгсөн хэвээр.',
        'Mean signed normal score of the ratios with a declared proximal side; positive reads proximal. Drawn between the cell centres; the cells are the values.':
            'Ойрын тал нь тодорхойлогдсон харьцаануудын тэмдэгтэй хэвийн онооны дундаж; эерэг нь эх үүсвэрт ойрыг заана. Нүдний төвүүдийн хооронд зурсан; утгууд нь нүднүүдийнх.',
        'The P50 of a sample at each cell. Drawn between the cell centres; the cells are the values.': 'Нүд бүр дэх дээжийн P50. Нүдний төвүүдийн хооронд зурсан; утгууд нь нүднүүдийнх.',
        'The probability of exceeding the level at each cell. Drawn between the cell centres; the cells are the values.': 'Нүд бүрт түвшнээс давах магадлал. Нүдний төвүүдийн хооронд зурсан; утгууд нь нүднүүдийнх.',
        // The contours and areas drawn between cell centres (between_centres.outline_layer):
        // the zonation's (zonation_sheets) and the deposit maps' (scene_deposits).
        '0 (neither proximal nor distal)': '0 (ойр ч биш, хол ч биш)',
        'Bayes factor against barren ground, contours': 'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор, контур',
        'relative weight, contours': 'харьцангуй жин, контур',
        'Deposit model ranked first, outlines': 'Нэгдүгээр эрэмбэтэй ордын загвар, хүрээ',
        'contours': 'контур',
        'A group is anomalous above its own percentile inside the area.': 'Бүлэг нь талбай доторх өөрийн перцентилээс дээш бол аномальтай.',
        // About
        'sealed runs drawn; nothing recalculated': 'битүүмжилсэн ажиллагаануудыг зурсан; юуг ч дахин тооцоогүй',
        "Every ground image of data is drawn cell for cell, each pixel the value of the cell it shows and drawn close up by nearest pixel, never blended with its neighbours, at its source's own cells, except the deposit maps, the geochemical zonation's surfaces and the magnetic grids, whose cells are finer than what they resolve or which are interpolated surfaces already: as their packages draw them, they are drawn between the cells' centres up to the edge of the mapped cells (the owner's decisions of 2 December 2026), from their values, each value interpolated linearly between the centres and only then coloured, so every colour drawn is its palette's, and contoured where they are drawn at their packages' levels, which a switch under the ground image turns off; their contours are outlines of their own too, hidden when the page opens. The hillshade, shaded on the terrain raster's own cells, and the satellite natural colour are pictures of the ground, not data, and are drawn bilinearly. A section is interpolated linearly between its model's cell centres for display (resistivity in log10); the values are the model's cells'. Ground images keep their legend's colours; Shade drapes by terrain, under Display, darkens them by the relief.":
            'Өгөгдлийн газрын зураг бүрийг эх үүсвэрийнхээ өөрийн нүдээр, нүд нүдээр нь зурна: пиксел бүр өөрийн харуулж буй нүдний утгатай бөгөөд ойроос харахад хамгийн ойрын пикселээр зурагдаж, хөршүүдтэйгээ хэзээ ч холилдохгүй. Үүнд ордын зургууд, геохимийн бүсчлэлийн гадаргууд ба соронзон орны торууд хамаарахгүй: тэдгээрийн нүд нь ялгаж чадах хэмжээнээсээ нарийн, эсвэл тэд аль хэдийн интерполяцласан гадарга тул багцынхаа зурдгаар нүдний төвүүдийн хооронд, зураглагдсан нүднүүдийн зах хүртэл (эзэмшигчийн 2026 оны 12-р сарын 2-ны шийдвэрүүд) утгаас нь зурна: утга бүрийг төвүүдийн хооронд шугаман интерполяцласны дараа л өнгөлдөг тул зурагдсан өнгө бүр өөрийн палитрынх байна; зурагдсан газарт нь багцынхаа түвшнүүдээр контур татах бөгөөд газрын зургийн доорх унтраалга контурыг унтраана; тэдгээрийн контур мөн хуудас нээгдэхэд нуугдсан тусдаа хүрээ болно. Газрын гадаргын растерын өөрийн нүдээр сүүдэрлэсэн рельефийн сүүдэрлэлт ба хиймэл дагуулын бодит өнгөт зураг нь өгөгдөл биш, газрын дүрслэл тул хоёр шугаман интерполяцаар зурагдана. Огтлолыг дэлгэцэнд харуулахын тулд загварын нүдний төвүүдийн хооронд шугаман интерполяцласан (хувийн цахилгаан эсэргүүцлийг log10-аар); утгууд нь загварын нүднүүдийнх. Газрын зургууд тэмдэглэгээнийхээ өнгийг хадгална; Харагдац хэсгийн «Газрын зургийг рельефээр сүүдэрлэх» сонголт тэдгээрийг рельефээр бараантуулна.',
        'Satellite layers are drawn as their run styles them, a quantity on the palette the colour standard now gives it; mineral-system and mineral-group maps in their package\'s class colours.':
            'Хиймэл дагуулын давхаргуудыг ажиллагааных нь загвараар, хэмжигдэхүүнийг өнгөний стандартын одоо оноосон шкалаар; ашигт малтмалын систем ба эрдсийн бүлгийн зургуудыг багцынх нь ангиллын өнгөөр зурсан.',
        "A section hangs below its line from the view's terrain in its shells' colours, its run's depth of investigation a black line across it. Shells are the bodies each run wrote. A joint 3-D IP model draws its chargeability shells and, apart from them, its conductors: conductivity (1000 divided by the resistivity, in mS/m) at or above its 90th and 97th percentiles over the ground every line speaks for, a line inverted for resistivity only included, solid where the resistivity's depth of investigation reaches; and its resistors, the resistivity in ohm m at or above its own 90th and 97th percentiles over the same ground, judged the same way; silicification and quartz veining can read resistive. Conductors and resistors are context, not deposit candidates, so they are hidden when the page opens and shown by their tick. Where a run records them, conductivity and resistivity are contoured on a logarithmic scale, and a cell the inversion held at a bound it was given (a resistivity floor or ceiling, the chargeability ceiling) is unknown and inside no shell.":
            'Огтлол бүр шугамынхаа доор харагдацын газрын гадаргаас бүрхүүлүүдийнхээ өнгөөр унжиж, ажиллагааныхаа судалгааны гүнийг хар шугамаар заана. Биетүүд нь ажиллагаа бүрийн бичсэн биетүүд юм. 3D ӨТ-ийн хамтарсан загвар нь цэнэглэгдэх чадварын биетүүдээ, тэднээс тусад нь дамжуулагч биетүүдээ зурна: шугам бүрийн хамрах газар дээрх цахилгаан дамжуулах чанарын (1000-г хувийн цахилгаан эсэргүүцэлд хуваасан, mS/m) 90 ба 97-р перцентил буюу түүнээс дээш хэсэг, зөвхөн эсэргүүцлээр урвуу бодлого хийсэн шугамыг оруулж, эсэргүүцлийн судалгааны гүн хүрэх хэсэгт цул; мөн эсэргүүцэл ихтэй биетүүдээ — мөн тэр газар дээрх хувийн цахилгаан эсэргүүцлийн (ohm m) өөрийн 90 ба 97-р перцентил буюу түүнээс дээш хэсэг, адил аргаар үнэлсэн; цахиуржилт ба кварцын судал эсэргүүцэл ихтэй харагдаж болно. Дамжуулагч ба эсэргүүцэл ихтэй биетүүд нь ордын нэр дэвшигч биш, зөвхөн орчны мэдээлэл тул хуудас нээгдэхэд нуугдаж, тэмдэглэгээгээр нь харагдана. Ажиллагаа бүртгэсэн бол цахилгаан дамжуулах чанар ба эсэргүүцлийг логарифм шкалаар контурласан бөгөөд урвуу бодлого өгөгдсөн хязгаартаа барьсан нүд (эсэргүүцлийн доод эсвэл дээд хязгаар, цэнэглэгдэх чадварын дээд хязгаар) тодорхойгүй тул аль ч биетэд орохгүй.',
        "A joint 3-D IP model also draws its chargeable ground split by the resistivity around it: the chargeability at or above its chargeable threshold in the cells below the model's median resistivity (chargeable, conductive) and in those at or above it (chargeable, resistive), where both are resolved; both are shown when the page opens, as is every chargeability shell. Where a model's lines measured chargeability over two decay windows, each window's lines are fitted on their own on the one resistivity, and their shells are named by those lines and drawn at their own levels.":
            'Хамтарсан 3D ӨТ загвар нь цэнэглэгдэх бүсээ хүрээлэх хувийн эсэргүүцлээр нь ангилж бас зурна: загварын эсэргүүцлийн медианаас бага нүднүүд дэх цэнэглэгдэлтийн босгоос дээш цэнэглэгдэх чадвар (цэнэглэгдэх, дамжуулагч), медиантай тэнцүү буюу их нүднүүд дэх нь (цэнэглэгдэх, эсэргүүцэл ихтэй), хоёулаа тодорхойлогдсон газарт; хуудас нээгдэхэд хоёулаа, мөн цэнэглэгдэх чадварын бүх биет харагдана. Загварын шугамууд цэнэглэгдэх чадварыг хоёр өөр унтралтын цонхоор хэмжсэн бол цонх тус бүрийн шугамуудыг нэг эсэргүүцэл дээр тус тусад нь тааруулж, бүрхүүлүүдийг тэдгээр шугамын нэрээр нэрлэж, өөрсдийн түвшинд зурна.',
        "Historical holes stand where their area's drilling specification places them, on the nominal straight path its calculation spreads their plausible positions around, collared on the view's terrain; their register analyses are shown in ppm.":
            'Түүхэн цооногуудыг талбайн өрөмдлөгийн тодорхойлолтын байрлуулсан газарт, тооцооны боломжит байрлалуудыг тойруулан тараасан нэрлэсэн шулуун замаар, харагдацын газрын гадарга дээр амсарлан зурсан; бүртгэлийн шинжилгээг нь ppm-ээр харуулна.',
        "Historical trenches are cut into the ground along the centre-lines or end points that place them, as wide and deep as their drawings state, else at the view's default, their walls in the colours of the zones their logs place along them by chainage from the first point.":
            'Түүхэн сувгуудыг байрлуулсан төвийн шугам эсвэл төгсгөлийн цэгүүдийн дагуу газарт ухсан байдлаар, зураг дээр нь бичсэн өргөн ба гүнээр, бичээгүй бол харагдацын анхдагч утгаар зурсан; хананууд нь бүртгэлд эхний цэгээс хэмжсэн зайгаар байрлуулсан бүсүүдийн өнгөтэй.',
        'Wall, no zone logged': 'Хана, бүс бүртгээгүй', 'Zone': 'Бүс',
        'Historical trench': 'Түүхэн суваг', 'Placed by': 'Байршлын эх сурвалж', 'Not estimated': 'Тооцоогүй',
        // The zones a historical trench's log names (trench_tables.ZONE_WORDS, HOUSE_ZONE_NAMES)
        'crush zone': 'бутлагдлын бүс', 'quartz vein': 'кварцын судал', 'kaolinisation': 'каолинжилт',
        'bleaching': 'цайралт', 'oxidation': 'исэлдэлт', 'iron staining': 'төмөржилт', 'crushing': 'бутлагдал',
        'tectonic': 'тектоник', 'fault': 'хагарал', 'silicification': 'цахиуржилт', 'sulphide': 'сульфид',
        'pyrite': 'пирит', 'chloritisation': 'хлоритжилт', 'albitisation': 'альбитжилт',
        'sericitisation': 'серицитжилт', 'beresite': 'березит',
        "Geochemical zonation: each soil population's proximity index and mapped P50 surfaces lie on the ground in the colours of the geochemistry package's zonation section, drawn between their cell centres, and their contours are outlines at the processing standard's levels, each named in its legend.":
            'Геохимийн бүсчлэл: хөрсний түүвэр бүрийн эх үүсвэрт ойр байдлын индекс ба зурагласан P50 гадаргууд геохимийн багцын бүсчлэлийн бүлгийн өнгөөр, нүдний төвүүдийн хооронд зурагдан газар дээр харагдана; тэдгээрийн контурууд нь боловсруулалтын стандартын түвшнүүдэд татсан хүрээ бөгөөд тус бүрийг тэмдэглэгээнд нь нэрлэсэн.',
        'LOCAL metres; no licence or model alignment.': 'ДОТООД метр; тусгай зөвшөөрөл, загвартай уялдаагүй.',
        'Point pXRF observations are not interval grades; logged lengths are not true widths. Path and display extent are assumptions or recorded log coverage, not an end-of-hole declaration.':
            'Цэгийн pXRF ажиглалт нь интервалын агуулга биш; бүртгэсэн урт нь жинхэнэ зузаан биш. Зам ба харуулах урт нь таамаглал эсвэл бүртгэлийн хамрах хүрээ бөгөөд цооногийн төгсгөлийн мэдэгдэл биш.',
        'Terrain support: {0}/{1} cells within source coverage; {2} nearest-value display fills; {3} unsupported cells omitted. Display terrain is not planning evidence.':
            'Газрын гадаргын дэмжлэг: {1} нүднээс {0} нь эх өгөгдлийн хүрээнд; {2} нүдийг хамгийн ойрын утгаар нөхсөн; дэмжлэггүй {3} нүдийг орхисон. Харуулсан газрын гадарга нь төлөвлөлтийн нотолгоо биш.',
        'Terrain: {0}–{1} m elevation': 'Газрын гадарга: {0}–{1} m өндөр', 'Laid on the terrain, which spans {0}–{1} m elevation': '{0}–{1} m өндөртэй газрын гадарга дээр буулгасан', 'Surface elevation: {0} m': 'Гадаргын өндөр: {0} m',
        'Too few lines to invert on their own, so this block has no bodies.': 'Дангаараа урвуу бодлого хийхэд шугам хангалтгүй тул энэ блокт биет алга.',
        "Shells show alternative thresholds of each model, one level of each quantity at a time. Flat caps can mark the terrain or model limits.": "Биетүүд загвар бүрийн өөр өөр босгыг харуулах бөгөөд хэмжигдэхүүн бүрийн нэг түвшинг нэг удаад харуулна. Хавтгай таг нь газрын гадарга эсвэл загварын хязгаарыг заасан байж болно.",
        "Each shell is drawn as the solid its model makes at the shell's level inside the depth of investigation ({0}, the levels the holes are judged at), closed where the resolved ground ends, ground outside the run's footprint counted as unresolved; no part of a shell beyond it is drawn as a body, since the data do not constrain that ground, and a shell that lies wholly beyond it says so in its list. The share inside is the share of its volume. Each shell's details keep its run's qualification. {1}":
            'Биет бүрийг загварынх нь судалгааны гүн доторх тухайн биетийн түвшинд үүсгэх цул хэлбэрээр зурсан ({0}; цооногуудыг үнэлэх түвшин), өгөгдлөөр тодорхойлогдсон газар дуусах хэсэгт хаагдсан, ажиллагааны хамрах хүрээнээс гадуурх газрыг тодорхойлогдоогүй гэж тооцсон; өгөгдөл тэр газрыг тодорхойлдоггүй тул түүнээс доорх хэсгийг биет болгон зураагүй бөгөөд бүхэлдээ түүнээс доор орших биет жагсаалтдаа үүнийгээ заана. Доторх хувь нь эзлэхүүний хувь юм. Биет бүрийн дэлгэрэнгүй нь ажиллагааныхаа үнэлгээг хадгална. {1}',
        // The magnetic models below their depth of investigation (the owner's decision of
        // 4 December 2026); drafts.
        "Show the magnetic models below their depth of investigation, under Geophysics and off when the page opens, draws each magnetic shell's part beyond its model's depth of investigation ({0}), where the model still holds the shell's level: solid in the shell's colour, as everything is, with darker dots, so it is told apart from the plain solid above it, which it meets where the solid is cut. Together they are the shell its run contoured, within the same ground, core depth, footprint and sensitivity floor. It is not a body: the readings constrain that ground too weakly to draw one there, and it is drawn so that a magnetic high over it is not taken for one the inversion missed.":
            'Геофизик хэсгийн Соронзон загваруудыг судалгааны гүнээсээ доош харуулах сонголт (хуудас нээгдэхэд унтраалттай) нь соронзон биет бүрийн загварынх нь судалгааны гүнээс доорх ({0}), загвар биетийн түвшинг хадгалсаар байгаа хэсгийг зурна: бусад бүх зүйлийн адил биетийнхээ өнгөөр цул, илүү бараан цэгтэй тул дээрх энгийн цулаас ялгагдах бөгөөд цулыг тасалсан газар түүнтэй нийлнэ. Хоёулаа нийлээд ажиллагааны контурласан биетийг ижил газрын гадарга, цөмийн гүн, хамрах хүрээ ба мэдрэмжийн доод хязгаарт бүрдүүлнэ. Энэ нь биет биш: уншилтууд тэр газрыг биет зурахад хэт сул тодорхойлдог бөгөөд түүний дээрх соронзон өндөрлөгийг урвуу бодлого алдсан гэж ойлгохгүйн тулд зурсан.',
        'Show the magnetic models below their depth of investigation (dotted)': 'Соронзон загваруудыг судалгааны гүнээсээ доош харуулах (цэгтэй)',
        'Depth of investigation': 'Судалгааны гүн',
        "The magnetic solids stop at their model's depth of investigation. Below it the model also holds susceptibility above the shell's level, which the readings constrain too weakly to draw as a body.":
            'Соронзон биетүүдийн цулыг загварынх нь судалгааны гүн хүртэл зурсан. Түүнээс доош загварт биетийн түвшнээс дээш соронзон мэдрэмж бас бий боловч уншилтууд түүнийг биет болгон зурахад хэт сул тодорхойлдог.',
        "Dotted, in its shell's colour: below the depth of investigation, not a body": 'Биетийнхээ өнгөөр, цэгтэй: судалгааны гүнээс доош, биет биш',
        'Show the magnetic models below their depth of investigation, under Geophysics, draws it dotted.':
            'Үүнийг цэгтэй зурахын тулд Геофизик хэсгийн Соронзон загваруудыг судалгааны гүнээсээ доош харуулах сонголтыг асаана уу.',
        'below the depth of investigation': 'судалгааны гүнээс доош',
        'wholly beyond the depth of investigation; drawn only dotted': 'бүхэлдээ судалгааны гүнээс доор; зөвхөн цэгтэй зурна',
        "Dotted, below the depth of investigation ({0}): the model holds the shell's level there, but the readings constrain it too weakly to draw as a body":
            'Цэгтэй, судалгааны гүнээс доош ({0}): загвар тэнд биетийн түвшинг хадгалдаг ч уншилтууд түүнийг биет болгон зурахад хэт сул тодорхойлдог',
        'Where this survey says to test ({0})': 'Энэ судалгааны шалгахыг санал болгосон газрууд ({0})',
        '{0} m planned': 'төлөвлөсөн {0} m', 'into {0}: top {1} m below ground, {2} m3': '{0} руу: орой газраас доош {1} m, {2} m3',
        "Geological model unit surfaces (GemPy), drawn solid.": "Геологийн загварын нэгжийн гадаргууд (GemPy), цул зурсан.",
        "The table's geometric axis bearing describes the extracted surface, not a measured geological strike. Depth-to-top droppers are drawn for the largest {0} parts, or for the part picked in the table, which lists every part's depth.":
            'Хүснэгтийн геометрийн тэнхлэгийн чиглэл нь гаргаж авсан гадаргыг тодорхойлох бөгөөд хэмжсэн геологийн суналт биш. Оройн гүний шугамыг хамгийн том {0} хэсэгт, эсвэл хүснэгтээс сонгосон хэсэгт зурна; хүснэгтэд хэсэг бүрийн гүн бий.',
        "Magnetisation direction (MVI): a {0} m cyan arrow from each part centroid along the part's mean magnetisation; a body magnetised by induction alone points along the Earth's field, remanent magnetisation may point along or across that field.":
            'Соронзлолын чиглэл (MVI): хэсэг бүрийн төвөөс дундаж соронзлолын дагуу {0} m урт цэнхэр сум; зөвхөн индукцээр соронзлогдсон биет Дэлхийн соронзон орны дагуу чиглэх ба үлдэгдэл соронзлол уг орны дагуу эсвэл хөндлөн чиглэж болно.',
        // Status, compass, tools
        'Cursor': 'Курсор', 'RL': 'Өндөр', 'VE': 'Босоо томруулалт', 'north': 'хойд', 'scale at the view centre': 'харагдацын төв дэх масштаб',
        'LOCAL metres | X {0}..{1} Y {2}..{3} Z {4}..{5} | Relative origin, not surveyed RL | vertical x{6}':
            'ДОТООД метр | X {0}..{1} Y {2}..{3} Z {4}..{5} | Харьцангуй эхлэл, хэмжсэн өндөр биш | босоо x{6}',
        'Off': 'Унтраах', 'Horizontal cut': 'Хэвтээ огтлол', 'Azimuth': 'Азимут',
        'Position': 'Байрлал', 'Thickness': 'Зузаан', 'Elevation': 'Өндөр', 'Through the view centre': 'Харагдацын төвөөр',
        'Face the section': 'Огтлол руу харах', 'Click two points on the view.': 'Харагдац дээр хоёр цэг дарна уу.',
        'Click the second point.': 'Хоёр дахь цэгийг дарна уу.', 'Slope distance': 'Налуу зай', 'Horizontal distance': 'Хэвтээ зай',
        'Vertical difference': 'Өндрийн зөрүү', 'Plunge': 'Уналт', 'Clear': 'Цэвэрлэх', 'Nothing drawn under the cursor.': 'Курсорын доор зураг алга.',
        // Sections and volumes drawn from the 3-D models' own cells
        "Sections through the 3-D models (Slice) and their volumes (Volume) are drawn from the models' own cells, each on its model's own 2nd-98th percentile stretch in its palette's full colour, as the packages draw them, or, with Stretch each section switched off in the legend, on the shells' fixed scale. A section is drawn as the packages draw their model sections: linearly between the centres of its model's cells, at each centre that cell's value, between centres never beyond the values of the cells around, over every cell holding a value in its run's footprint above its core depth, up to the ground, its black line the depth of investigation, below which it goes on. A volume draws each cell at or above its cutoff whole, at its own size, and leaves out what the shells leave out: cells beyond the depth of investigation (a magnetic model's are drawn dotted on demand, as its shells' are), above the ground, below the core depth, outside the footprint, below the sensitivity floor or held at a bound of the inversion. A volume's count of cells and cubic metres measure model cells, not tonnage or a resource.":
            '3D загваруудын огтлол (Огтлол) ба эзлэхүүнийг (Эзлэхүүн) загваруудын өөрсдийн нүднээс, багцуудын зурдгийн адил тус бүрийг загварынхаа өөрийн 2–98-р перцентилийн сунгалттай, палитрын бүрэн өнгөөр, эсвэл тайлбар дахь «Зүсэлт бүрийг өөрийн сунгалтаар»-ыг унтраасан үед бүрхүүлүүдийн тогтмол шкалаар зурна. Огтлолыг багцууд загварын огтлолоо зурдгийн адил зурна: загварын нүднүүдийн төвүүдийн хооронд шугаман байдлаар, төв бүрт тухайн нүдний утга, төвүүдийн хооронд эргэн тойрны нүднүүдийн утгаас хэзээ ч гарахгүй, ажиллагааныхаа хамрах хүрээнд цөмийн гүнээс дээш утгатай бүх нүдэн дээр газрын гадарга хүртэл; хар шугам нь судалгааны гүн бөгөөд огтлол түүнээс доош үргэлжилнэ. Эзлэхүүн хязгаарын утгад хүрсэн буюу түүнээс дээш нүд бүрийг бүтнээр нь, өөрийн хэмжээгээр зурж, бүрхүүлүүдийн орхидог зүйлийг орхино: судалгааны гүнээс доош нүднүүд (соронзон загварынхыг бүрхүүлүүдийнх шиг хүсэлтээр цэгтэй зурна), газраас дээш, цөмийн гүнээс доош, хамрах хүрээнээс гадуур, мэдрэмжийн доод хязгаараас доош эсвэл инверсийн хязгаарт тогтсон нүднүүд. Эзлэхүүний нүдний тоо ба шоо метр нь загварын нүдийг хэмжинэ; тонн эсвэл нөөц биш.',
        "The model's own 2nd-98th percentile stretch over its cells inside the depth of investigation that the view's solids hold, in its palette's full colour, as the packages draw it; values beyond it take its end colours.":
            'Загварын өөрийн 2–98-р перцентилийн сунгалт, харагдацын биетүүдийн хамардаг судалгааны гүн доторх нүднүүдээр нь, палитрын бүрэн өнгөөр, багцуудын зурдгийн адил; үүнээс гадуурх утгууд төгсгөлийн өнгөө авна.',
        "Drawn as the packages draw a model: between the centres of its cells, at each centre its own value and nowhere beyond the values of the cells around, over every cell of its run up to the ground. The black line is the depth of investigation; the section goes on below it.":
            'Багцуудын загвар зурдгийн адил зурсан: нүднүүдийн төвүүдийн хооронд, төв бүрт тухайн нүдний өөрийн утга, хаана ч эргэн тойрны нүднүүдийн утгаас хэтрэхгүй, ажиллагааныхаа бүх нүдэн дээр газрын гадарга хүртэл. Хар шугам нь судалгааны гүн; огтлол түүнээс доош үргэлжилнэ.',
        'Choose a section or a depth to draw the model on.': 'Загварыг зурах огтлол эсвэл гүнийг сонгоно уу.',
        "The model's cells could not be read.": 'Загварын нүднүүдийг уншиж чадсангүй.', "Reading the model's cells…": 'Загварын нүднүүдийг уншиж байна…',
        'The section does not cross this model.': 'Огтлол энэ загварыг огтлолцохгүй байна.',
        "This model has more cells than the device's textures hold": 'Энэ загварын нүд төхөөрөмжийн текстурт багтахаас олон байна',
        "The page holds no colour band for this model's scale": 'Хуудсанд энэ загварын масштабын өнгөний зурвас алга',
        'Cutoff': 'Хязгаарын утга', "A cutoff of the reader's own.": 'Уншигчийн өөрөө сонгосон хязгаарын утга.',
        'a fixed level, the same in every model of the quantity': 'тогтмол түвшин, тухайн хэмжигдэхүүний бүх загварт ижил',
        'the {0}th percentile of the model over the ground its run took it on': 'ажиллагааных нь авсан талбай дахь загварын {0}-р перцентиль',
        'the level its run drew the shell at': 'ажиллагаа нь бүрхүүлийг зурсан түвшин',
        "The cells and cubic metres are the model's cells at or above the cutoff, each at its own size: not a tonnage, a grade or a resource.":
            'Нүд ба шоо метр нь хязгаарын утгад хүрсэн буюу түүнээс дээш загварын нүднүүд бөгөөд тус бүр өөрийн хэмжээтэй: тонн, агуулга эсвэл нөөц биш.',
        "Cells above the model's 98th percentile take its stretch's top colour, as its sections draw them: they are its extreme cells, told apart by switching Stretch each section off in the legend.":
            'Загварын 98-р перцентилээс дээш нүднүүд сунгалтын дээд өнгийг огтлолууд дээрх шигээ авна: эдгээр нь загварын хамгийн өндөр утгатай нүднүүд бөгөөд тайлбар дахь «Зүсэлт бүрийг өөрийн сунгалтаар»-ыг унтрааж ялгана.',
        'Below the depth of investigation (dotted)': 'Судалгааны гүнээс доош (цэгтэй)', 'Values drawn': 'Зурсан утгууд', '{0} cells, {1} m³': '{0} нүд, {1} m³',
        // The hole sketch (scene_sketch.ts), 8 December 2026; drafts.
        'Sketch': 'Ноорог', 'Sketch a proposed hole and preview what it passes through': 'Санал болгох цооногийн ноорог зурж, юуг дайрахыг нь урьдчилан харах',
        'Sketch a hole': 'Цооногийн ноорог', 'New hole': 'Шинэ цооног', 'Remove': 'Хасах', 'Hole': 'Цооног', 'Hole id': 'Цооногийн дугаар',
        'Drill region': 'Өрөмдлөгийн муж', 'Azimuth (grid)': 'Азимут (торын)', 'Move the collar': 'Амсрыг зөөх', 'Aim at a point': 'Цэг рүү чиглүүлэх',
        'Click the ground to place the collar.': 'Амсрыг байрлуулах газрын гадарга дээр дарна уу.',
        'Click a point to aim the hole at it, or set the angles below.': 'Цооногийг чиглүүлэх цэг дээр дарна уу, эсвэл доор өнцгүүдийг тохируулна уу.',
        'Set the hole below, or aim it at a point.': 'Цооногийг доор тохируулна уу, эсвэл цэг рүү чиглүүлнэ үү.',
        'Aim at a point below the collar.': 'Амсраас доош орших цэг рүү чиглүүлнэ үү.',
        'Collar RL': 'Амсрын өндөр', "{0} m on the view's ground": 'харагдацын газрын гадарга дээр {0} m',
        'No ground at the collar in this view': 'Энэ харагдацад амсрын доор газрын гадарга алга',
        'No licence boundary in this view': 'Энэ харагдацад тусгай зөвшөөрлийн хил алга', 'Collar outside the licence': 'Амсар тусгай зөвшөөрлийн гадна',
        'Collar inside; the whole trace inside in plan': 'Амсар дотор; цооногийн зам планд бүхэлдээ дотор',
        'Collar inside; the trace leaves the licence in plan': 'Амсар дотор; цооногийн зам планд тусгай зөвшөөрлөөс гарна',
        // What the sketched hole's drill calculation asks of it (scene_sites.collar_rules)
        'Drill calculation': 'Өрөмдлөгийн тооцоо', 'Rigs': 'Өрмийн машинууд', 'Reading…': 'Уншиж байна…',
        '{0}, whose region the hole is aimed at': '{0} — цооног түүний муж руу чиглэсэн',
        '{0}, whose collar ground holds the collar': '{0} — амсар түүний амсрын талбайд байрлана',
        "No drill calculation's collar ground in this view holds the collar": 'Энэ харагдац дахь аль ч өрөмдлөгийн тооцооны амсрын талбайд энэ амсар багтахгүй',
        "No drill calculation's collar slope in this view holds the collar": 'Энэ харагдац дахь аль ч өрөмдлөгийн тооцооны амсрын налуугийн давхарга энэ амсрыг агуулахгүй',
        "No drill calculation's vehicle reach in this view holds the collar": 'Энэ харагдац дахь аль ч өрөмдлөгийн тооцооны тээврийн хэрэгслийн хүртээмжийн давхарга энэ амсрыг агуулахгүй',
        'Outside the ground the run searched its collars in': 'Тооцоо амсар хайсан талбайн гадна',
        "The collar's cell holds no slope": 'Амсрын нүдэнд налуугийн утга алга', "The collar's cell holds no reach class": 'Амсрын нүдэнд хүртээмжийн ангилал алга',
        "{0}° in the collar's {1} m cell: within the {2}° limit": 'Амсрын {1} m нүдэнд {0}°: {2}°-ын хязгаарт багтана',
        "{0}° in the collar's {1} m cell: steeper than the {2}° limit": 'Амсрын {1} m нүдэнд {0}°: {2}°-ын хязгаараас эгц',
        'The run declared no vehicle reach': 'Тооцоо тээврийн хэрэгслийн хүртээмж тодорхойлоогүй',
        "The view holds no record of the run's rigs": 'Харагдацад тооцооны өрмийн машинуудын бүртгэл алга', 'The run declared no rigs': 'Тооцоо өрмийн машин тодорхойлоогүй',
        '{0} drill it at {1}': '{0} үүнийг {1} хэмжээгээр өрөмдөнө', 'None at {0}: {1}': '{0} хэмжээгээр аль нь ч өрөмдөхгүй: {1}',
        'flatter than {0}°': '{0}°-аас хэвгий', 'steeper than {0}°': '{0}°-аас эгц', 'longer than its {0} m': 'өөрийн {0} m-ээс урт', 'drills no {0}': '{0} өрөмддөггүй',
        // The summary line before the download: each rule passed or broken, joined into one sentence
        'As sketched: {0}.': 'Ноорог ёсоор: {0}.', '{0} not read': '{0} уншигдаагүй', '{0} not read yet': '{0} хараахан уншигдаагүй',
        'collar slope': 'амсрын налуу', 'vehicle reach': 'тээврийн хэрэгслийн хүртээмж', 'rigs': 'өрмийн машинууд',
        'collar slope within the {0}° limit ({1}°)': 'амсрын налуу {0}°-ын хязгаарт багтана ({1}°)', 'too steep at the collar ({0}° > {1}°)': 'амсар хэт эгц ({0}° > {1}°)',
        'reached by a vehicle': 'тээврийн хэрэгсэл хүрнэ', 'not reached by a vehicle': 'тээврийн хэрэгсэл хүрэхгүй', 'no vehicle reach declared': 'тээврийн хэрэгслийн хүртээмж тодорхойлоогүй',
        'drilled by {0}': '{0} өрөмдөнө', 'no rig declared': 'өрмийн машин тодорхойлоогүй',
        'no rig can drill {0}° (flatter than {1}°)': 'аль ч өрмийн машин {0}°-аар өрөмдөж чадахгүй ({1}°-аас хэвгий)',
        'no rig can drill {0}° (steeper than {1}°)': 'аль ч өрмийн машин {0}°-аар өрөмдөж чадахгүй ({1}°-аас эгц)',
        'no rig can drill {0} m of {1} (at most {2} m)': 'аль ч өрмийн машин {1} хэмжээгээр {0} m өрөмдөж чадахгүй (дээд тал нь {2} m)',
        'no rig can drill {0}° and {1} m': 'аль ч өрмийн машин {0}°, {1} m цооног өрөмдөж чадахгүй',
        'inside the licence': 'тусгай зөвшөөрлийн дотор', 'collar outside the licence': 'амсар тусгай зөвшөөрлийн гадна',
        'the trace leaves the licence': 'цооногийн зам тусгай зөвшөөрлөөс гарна', 'no licence boundary in this view': 'энэ харагдацад тусгай зөвшөөрлийн хил алга',
        'Shell or body': 'Бүрхүүл эсвэл биет', 'Along the hole, m': 'Цооногийн дагуу, m', 'Vertical depth, m': 'Босоо гүн, m',
        'Crosses none of the shells and bodies shown.': 'Харуулж буй бүрхүүл, биетүүдийн алийг нь ч дайрахгүй.',
        '{0} shells or bodies shown are still loading and are not counted yet.': 'Харуулж буй {0} бүрхүүл эсвэл биет ачаалагдаж байгаа тул хараахан тооцоогүй.',
        'Download for the drill calculation': 'Өрөмдлөгийн тооцоонд зориулж татах',
        'Each hole needs its id and drill region, and no two holes may share an id.': 'Цооног бүрд дугаар ба өрөмдлөгийн муж хэрэгтэй; хоёр цооног нэг дугаартай байж болохгүй.',
        "A preview, not a score: the drill calculation scores a hole once it is declared in its specification (designs.declared), as it scores its own designs on the region the hole names: a target volume, near miss, deposit-hypothesis body or best exploration ground. The crossings are read from the bodies this view draws. The collar's slope and vehicle reach are read from the calculation's own Collar slope and Vehicle reach layers, in the cell holding the collar, and the rigs are those it declared. The calculation reads the slope again at the collar itself, which can differ from its cell's by a degree or so, so for a collar near the limit the calculation decides.":
            'Энэ нь урьдчилсан харагдац бөгөөд үнэлгээ биш: цооногийг өрөмдлөгийн тооцооны тодорхойлолтод бүртгэсний дараа тооцоо түүнийг заасан муж дээрх өөрийн хувилбаруудыг үнэлдэг шигээ үнэлнэ; муж нь зорилтот эзлэхүүн, зорилтод ойртсон газар, ордын таамаглалын биет эсвэл хамгийн сайн хайгуулын газар байна. Дайрах хэсгүүдийг энэ харагдацын зурсан биетүүдээс уншина. Амсрын налуу ба тээврийн хэрэгслийн хүртээмжийг тооцооны өөрийн Амсрын налуу ба Тээврийн хэрэгслийн хүртээмж давхаргуудаас амсрыг агуулсан нүдэнд уншиж, өрмийн машинууд нь тооцооны тодорхойлсон машинууд байна. Тооцоо налууг амсар дээр нь дахин уншдаг бөгөөд энэ нь нүдний утгаас нэг орчим градусаар зөрж болох тул хязгаарт ойр амсрын хувьд тооцоо шийднэ.',
        // Core pXRF tracks on the fixed element classes
        'Core pXRF: fixed element classes': 'Кернийн pXRF: элементийн тогтмол ангилал',
        'Core pXRF tracks: up to {0} elements, on fixed classes': 'Кернийн pXRF зурвас: тогтмол ангиллаар, {0} хүртэлх элемент',
        'Not offered ({0})': 'Санал болгоогүй ({0})', 'palette {0}': 'өнгөний шкал {0}',
        'Below detection: class not known': 'Илрүүлэх хязгаараас доош: ангилал тодорхойгүй',
        'Not converted to the reference scale: as read, no class': 'Жишиг шкалд хөрвүүлээгүй: уншсанаар, ангилалгүй',
        'Tracks beside each hole, left to right: {0}': 'Цооног бүрийн хажуугийн зурвас, зүүнээс баруун тийш: {0}',
        'Background': 'Суурь', 'Weak': 'Сул', 'Moderate': 'Дунд', 'Strong': 'Хүчтэй', 'Very strong': 'Маш хүчтэй', 'Highest': 'Хамгийн өндөр',
        '{0}, core pXRF': '{0}, кернийн pXRF', 'Value': 'Утга', 'Scale': 'Шкал', 'Converted': 'Хөрвүүлсэн эсэх', 'Coverage': 'Хамрах хувь',
        'Not on the reference scale': 'Жишиг шкал дээр биш', '{0} to {1} {2} ({3}% below detection)': '{0}-аас {1} {2} ({3}% нь илрүүлэх хязгаараас доош)',
        'open': 'хязгааргүй', 'another instrument': 'өөр багаж',
        'No: the database did not convert this instrument for this element and hole': 'Үгүй: мэдээллийн сан энэ багажийг энэ элемент ба цооногт хөрвүүлээгүй',
        'Yes: {0}% of it converted from {1}': 'Тийм: {0}% нь {1}-аас хөрвүүлсэн', 'No: read by the reference instrument': 'Үгүй: жишиг багажаар уншсан',
        'Not known: readings below detection leave it open': 'Тодорхойгүй: илрүүлэх хязгаараас доош уншилтын улмаас нээлттэй',
        'None: not on the reference scale': 'Байхгүй: жишиг шкал дээр биш', '{0}% of the interval read': 'Интервалын {0}%-ийг уншсан',
        'Readings not on the reference scale': 'Жишиг шкал дээр биш уншилтууд', 'Fixed scale': 'Тогтмол шкал',
        'Value as read': 'Уншсан утга', 'Why not converted': 'Хөрвүүлээгүй шалтгаан', 'Range': 'Хүрээ', 'Basis': 'Үндэслэл',
        'Drilled holes are drawn in colours no data is drawn in: the current drilling\'s in neon magenta, the historical campaigns\' in sage green. Core pXRF runs beside them as tracks of the database\'s composites, each in a class of its element\'s fixed scale (config/methodology/element_scales.json): the same classes and colours on every hole and every licence, from twice the element\'s crustal abundance to the low-end grade of a deposit type. Grey: below detection, its class not known. Hatched: read only by an instrument whose readings the database did not convert to the reference scale, shown as read and given no class. pXRF is screening grade; a class is not a grade.':
            'Өрмийн цооногийг ямар ч өгөгдөлд хэрэглэгддэггүй өнгөөр зурна: одоогийн өрөмдлөгийнхийг неон ягаан, түүхэн өрөмдлөгийнхийг саарал ногоон өнгөөр. Кернийн pXRF-ийг мэдээллийн сангийн нийлмэл дээжийн зурвас болгон шугамын хажуугаар харуулна; нийлмэл дээж бүр элементийнхээ тогтмол шкалын (config/methodology/element_scales.json) нэг ангилалд орно: ангилал ба өнгө нь бүх цооног, бүх тусгай зөвшөөрөлд ижил бөгөөд элементийн царцдасын дундаж агуулгын хоёр дахин ихээс ордын төрлийн доод түвшний агуулга хүртэл үргэлжилнэ. Саарал: илрүүлэх хязгаараас доош, ангилал тодорхойгүй. Зураасан: мэдээллийн сан жишиг шкалд хөрвүүлээгүй багажаар л уншсан, уншсанаар нь харуулж ангилал өгөөгүй. pXRF нь шүүлтийн түвшний хэмжилт; ангилал нь агуулга биш.',
        // Proposed drill holes
        'Proposed drill holes': 'Санал болгож буй өрмийн цооногууд', 'Proposed holes': 'Санал болгож буй цооног',
        'Proposed drill hole': 'Санал болгож буй өрмийн цооног', 'Resource hole': 'Нөөцийн цооног', 'Exploration hole': 'Хайгуулын цооног',
        'Not classed': 'Ангилаагүй', 'Not classed: no hole-value run': 'Ангилаагүй: цооногийн үнэ цэнийн ажиллагаа өгөгдөөгүй',
        'Not worth drilling': 'Өрөмдөх үнэ цэнэгүй', 'Not valued by its hole-value run': 'Цооногийн үнэ цэнийн ажиллагаа үүнийг үнэлээгүй',
        'At each base rate': 'Суурь давтамж тус бүрээр', 'Base rate': 'Суурь давтамж',
        'Proposed drill hole: planned, not drilled': 'Санал болгож буй өрмийн цооног: төлөвлөсөн, өрөмдөөгүй',
        "Planned, not drilled, each in the colour its drill package draws it in, by its place in its drill calculation's programme:":
            "Төлөвлөсөн, өрөмдөөгүй; тус бүр өрөмдлөгийн багцад зурагдсан өнгөөрөө, өрөмдлөгийн тооцооныхоо хөтөлбөр дэх байраар:",
        'Programme hole {0}': 'Хөтөлбөрийн цооног {0}',
        "Line: the planned path. Sleeve: the predicted target interval, or a deposit-body hole's stretch through its body. Wider: the best-ranked hole of each drill calculation.":
            'Шугам: төлөвлөсөн чиглэл. Ханцуй: таамагласан зорилтот интервал, эсвэл ордын биетийн цооногийн биетийг дайрах хэсэг. Өргөн: өрөмдлөгийн тооцоо бүрийн хамгийн өндөр эрэмбэтэй цооног.',
        'Rank': 'Эрэмбэ', 'Value of information': 'Мэдээллийн үнэ цэнэ', 'Cost': 'Зардал', 'Net value': 'Цэвэр үнэ цэнэ',
        'Hit fraction': 'Зорилтод тусах хувь', 'Target tested': 'Шалгах зорилт', 'Planned length': 'Төлөвлөсөн урт',
        'Predicted intervals': 'Таамагласан интервалууд', 'Interval': 'Интервал', 'Along the hole': 'Цооногийн дагуу', 'Expected': 'Хүлээгдэж буй',
        'Model class': 'Загварын ангилал', 'Runs': 'Ажиллагаанууд', 'Drill run': 'Өрөмдлөгийн тооцооны ажиллагаа', 'Design': 'Зураг төсөл',
        'Target volume': 'Зорилтот эзлэхүүн', 'Candidate': 'Хувилбарын төрөл', 'Programme hole': 'Хөтөлбөрийн цооног',
        'Pareto-optimal option': 'Парето-оновчтой хувилбар', 'Hole-value run': 'Цооногийн үнэ цэнийн ажиллагаа', 'Hole-value rank': 'Үнэ цэнийн эрэмбэ',
        'Target zone': 'Зорилтот бүс', 'Target ground': 'Зорилтот газар', 'Predicted rock': 'Таамагласан чулуулаг', 'Grade': 'Агуулга',
        '{0} of {1}, by the value of its information less its cost': '{1}-ээс {0}-р, мэдээллийн үнэ цэнээс зардлыг хассанаар',
        "{0} of {1}, in its drill programme's order": '{1}-ээс {0}-р, өрөмдлөгийн хөтөлбөрийн дарааллаар',
        '{0} ± {1} (standard error)': '{0} ± {1} (стандарт алдаа)', '{0} of {1} candidates': '{1} хувилбараас {0}-р',
        '{0} on the planned path; {1} over its deviated paths': 'төлөвлөсөн чиглэлд {0}; хазайх чиглэлүүдэд {1}',
        'hit fraction {0}; expected {1} m inside': 'тусах хувь {0}; зорилт дотор хүлээгдэх урт {1} m',
        'entry {0}–{1} m, exit {2}–{3} m (P10–P90)': 'орох {0}–{1} m, гарах {2}–{3} m (P10–P90)',
        'target in {0} of realisations': 'хувилбаруудын {0}-д зорилт', 'in {0} of geological models': 'геологийн загваруудын {0}-д',
        'P({0} > {1} {2}) {3}; expected {4} {2}': 'P({0} > {1} {2}) {3}; хүлээгдэх {4} {2}',
        'galena (Pb)': 'галенит (Pb)', 'sphalerite (Zn)': 'сфалерит (Zn)', 'chalcopyrite (Cu)': 'халькопирит (Cu)', 'molybdenite (Mo)': 'молибденит (Mo)',
        'silver in galena and sulphosalts (Ag)': 'галенит ба сульфосолийн доторх мөнгө (Ag)', 'gold with pyrite and arsenopyrite (Au)': 'пирит, арсенопириттэй алт (Au)',
        'scheelite (W)': 'шеелит (W)', 'cassiterite (Sn)': 'касситерит (Sn)', 'bismuthinite (Bi)': 'висмутин (Bi)', 'pyrite (Fe)': 'пирит (Fe)',
        'Proposed drill holes are the holes the drill calculations designed, as their drill packages draw them: each drawn in the colour its drill package draws it in, by its place in its calculation\'s programme (the first hole lime, the later ones orange, gold, dark orchid, chocolate, hot pink and slate blue in turn, a Pareto-optimal option deep sky blue), a continuous line along its planned straight path and a sleeve wider over its predicted target interval, from the run\'s median entry to its median exit, where the drilled holes are neon magenta and the historical holes sage green. A hole\'s class (a resource hole, an exploration hole or not worth drilling, as its hole-value run classes it at its base rate of record, its details giving its class and value at each published base rate; not classed where no hole-value run values it) is not its colour: its row in the list and its details name it. The best-ranked hole of each drill calculation is drawn wider. Where a calculation drew contingent plans, its programme holes and the holes the plans name are drawn, whatever their class; otherwise its programme and Pareto-optimal options, less the options and target holes a hole-value run classes as not worth drilling. A hole\'s value of information is about the target its details name as tested; the values of holes about the same target are alternatives, not a sum. A planned path is not a drilled one, and its intervals are predictions over the calculation\'s plausible models. Each hole carries its tier: a target hole is aimed at a target volume; a near-miss hole (its id carries NM) at ground whose persistence came near the bar without clearing it, at any depth, proposed beside the target holes or in their place; a deposit-body hole (DB) through a deposit-hypothesis body that glows, its leading deposit model\'s Bayes factor against barren ground at least 3, brightest body first, where no hole proposed before it already runs through the body, drawn a sleeve wider over its stretch through the body, and its details name the body; a best exploration hole (EX) at the ground closest to being a target, only where the calculation proposes no target, near-miss or deposit-body hole. Near-miss, deposit-body and best exploration holes are not target holes, and their details say so.':
            'Санал болгож буй өрмийн цооногууд нь өрөмдлөгийн тооцоонуудын зураг төсөлдсөн цооногууд бөгөөд өрөмдлөгийн багцуудтай адил зурсан: цооног бүрийг өрөмдлөгийн багцад нь зурагдсан өнгөөр, тооцооныхоо хөтөлбөр дэх байраар (эхний цооног шар ногоон, дараагийнхууд нь ээлжлэн улбар шар, алтлаг шар, бараан нил ягаан, шоколадан бор, тод ягаан, шифер хөх, Парето-оновчтой хувилбар тэнгэрийн цэнхэр), төлөвлөсөн шулуун чиглэлийн дагуу тасралтгүй шугамаар, таамагласан зорилтот интервал дээр нь (ажиллагааны медиан орох цэгээс медиан гарах цэг хүртэл) илүү өргөн ханцуйгаар зурсан бол өрөмдсөн цооногуудыг неон ягаан, түүхэн цооногуудыг саарал ногоон өнгөөр зурна. Цооногийн ангилал (цооногийн үнэ цэнийн ажиллагаа үндсэн суурь давтамжаараа ангилсан нөөцийн цооног, хайгуулын цооног эсвэл өрөмдөх үнэ цэнэгүй; дэлгэрэнгүй нь хэвлэн нийтлэгдсэн суурь давтамж тус бүрээрх ангилал, үнэ цэнийг өгнө; цооногийн үнэ цэнийн ажиллагаа үнэлээгүй бол ангилаагүй) нь өнгөөр илэрхийлэгдэхгүй: жагсаалт дахь мөр болон дэлгэрэнгүй нь түүнийг нэрлэнэ. Өрөмдлөгийн тооцоо бүрийн хамгийн өндөр эрэмбэтэй цооногийг илүү өргөн зурсан. Тооцоо нөхцөлт төлөвлөгөө гаргасан бол түүний хөтөлбөрийн цооногууд болон төлөвлөгөөнүүдийн нэрлэсэн цооногуудыг ангиллаас үл хамааран зурна; эс бөгөөс хөтөлбөр болон Парето-оновчтой хувилбаруудыг, цооногийн үнэ цэнийн ажиллагаа өрөмдөх үнэ цэнэгүй гэж ангилсан хувилбарууд болон зорилтот цооногуудыг хасаж зурна. Цооногийн мэдээллийн үнэ цэнэ нь дэлгэрэнгүйд нь шалгах зорилт гэж заасан зорилтын тухай; нэг зорилтын тухай цооногуудын үнэ цэнэ нь бие биеэ орлох хувилбарууд бөгөөд тэдгээрийг нэмэхгүй. Төлөвлөсөн чиглэл нь өрөмдсөн цооног биш бөгөөд интервалууд нь тооцооны боломжит загварууд дээрх таамаглал юм. Цооног бүр өөрийн түвшинтэй: зорилтот цооног нь зорилтот эзлэхүүн рүү чиглэнэ; зорилтод ойртсон газрын цооног (дугаартаа NM агуулна) нь тогтвортой байдал нь босгод ойртсон боловч давж гараагүй газар руу гүнээс үл хамааран чиглэх бөгөөд зорилтот цооногуудын хажуугаар эсвэл тэдгээрийн оронд санал болгогдоно; ордын биетийн цооног (DB) нь тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор нь 3-аас багагүй, гэрэлтэж буй ордын таамаглалын биетийг дайрах бөгөөд хамгийн тод биетээс эхлэн, өмнө нь санал болгосон цооног тухайн биетийг дайраагүй үед санал болгогдож, биетийг дайрах хэсэгтээ илүү өргөн ханцуйгаар зурагдах ба дэлгэрэнгүйд нь биетийг нэрлэнэ; хамгийн сайн хайгуулын цооног (EX) нь зорилт болоход хамгийн ойр газар руу чиглэх бөгөөд тооцоо зорилтот, зорилтод ойртсон газрын эсвэл ордын биетийн цооног санал болгоогүй үед л санал болгогдоно. Зорилтод ойртсон газрын, ордын биетийн болон хамгийн сайн хайгуулын цооногууд нь зорилтот цооног биш бөгөөд дэлгэрэнгүйд нь үүнийг заасан.',
        // A proposed hole or trench kept though no site met the slope limit and the vehicle reach
        'Site': 'Байршил', 'Note': 'Тайлбар', 'Too steep for a rig': 'Өрмийн машин зогсоход хэт эгц',
        'No vehicle reaches it': 'Тээврийн хэрэгсэл хүрэхгүй',
        // A deposit-body hole kept though no design met a limit of the hole, and one through a
        // body whose run ranks barren ground first (the owner's decisions of 8 December 2026)
        "Beyond the hole's limits": 'Цооногийн хязгаараас гадуур',
        'no declared rig can drill it': 'тодорхойлсон аль ч өрмийн машин өрөмдөж чадахгүй',
        'a drilled or context hole': 'өрөмдсөн эсвэл орчны цооног',
        'Flag': 'Тэмдэглэгээ',
        "barren ground ranked first; drilled on its evidence (owner's decision of 8 December 2026)":
            'хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй; нотолгоонд нь үндэслэн өрөмдөнө (эзэмшигчийн 2026 оны 12-р сарын 8-ны шийдвэр)',
        "barren ground ranked first; trenched on its evidence (owner's decision of 8 December 2026)":
            'хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй; нотолгоонд нь үндэслэн суваг малтана (эзэмшигчийн 2026 оны 12-р сарын 8-ны шийдвэр)',
        // Where a proposed hole or trench stands, and each drill programme's collar ground
        // (scene_sites), 8 December 2026
        'Collar slope': 'Амсрын налуу', 'Vehicle reach': 'Тээврийн хэрэгслийн хүртээмж', 'Vehicle route': 'Тээврийн хэрэгслийн зам',
        '{0} m over the ground from outside the licence or a declared track': 'тусгай зөвшөөрлийн гаднаас эсвэл тодорхойлсон замаас газрын гадаргуугаар {0} m',
        'Open water or wet ground': 'Задгай ус эсвэл намгархаг газар', 'Inside a declared no-go area': 'Тодорхойлсон хориотой бүсийн дотор',
        'No move to a neighbouring cell within the limits': 'Хязгаарын дотор хөрш нүд рүү шилжих боломжгүй',
        'Drivable, not reached from the open plain': 'Явах боломжтой, гэхдээ задгай талаас хүрэхгүй', 'Reached from the open plain': 'Задгай талаас хүрдэг',
        // What a class of the collar slope allows (scene_sites.SLOPE_ALLOWS)
        'any vehicle way; a collar may stand': 'тээврийн хэрэгсэл аль ч чиглэлд явж болно; амсар байрлаж болно',
        'a collar may stand; a vehicle may climb along it but not cross it': 'амсар байрлаж болно; тээврийн хэрэгсэл налууг дагуулан өгсөж, уруудаж болох ч хөндлөн гарч болохгүй',
        'a collar may stand; too steep for a vehicle': 'амсар байрлаж болно; тээврийн хэрэгсэлд хэт эгц',
        'any vehicle way; too steep for a collar': 'тээврийн хэрэгсэл аль ч чиглэлд явж болно; амсарт хэт эгц',
        'a vehicle may climb along it but not cross it; too steep for a collar': 'тээврийн хэрэгсэл налууг дагуулан өгсөж, уруудаж болох ч хөндлөн гарч болохгүй; амсарт хэт эгц',
        'too steep for a collar or a vehicle': 'амсар болон тээврийн хэрэгсэлд хэт эгц',
        'a collar may stand': 'амсар байрлаж болно', 'too steep for a collar': 'амсарт хэт эгц',
        "Each drill programme lists two ground images of the ground its collars were searched in, hidden when the page opens: the vehicle reach, where a vehicle can drive from the open plain or a declared track within the drill calculation's slope limits, cell for cell as the run wrote it; and the collar slope, the ground's slope across 25 m as the calculation reads it for a collar, in classes at the calculation's collar and vehicle limits, the pointer reading a cell's slope. The run writes no slope grid, so the view works it out with the calculation's own function on the run's own terrain. A hole or trench whose id carries an asterisk was kept though no site of its ground met these limits; its details give its collar slope and, where a vehicle reaches it, its route length.":
            'Өрөмдлөгийн хөтөлбөр бүр амсруудаа хайсан газрынхаа хоёр газрын зургийг жагсаадаг бөгөөд хуудас нээгдэхэд нуугдсан байна: тээврийн хэрэгслийн хүртээмж буюу өрөмдлөгийн тооцооны налуугийн хязгаарын дотор задгай тал эсвэл тодорхойлсон замаас тээврийн хэрэгсэл явж чадах газар, ажиллагааны бичсэнээр нүд нүдээр нь; амсрын налуу буюу тооцоо амсарт уншдаг шиг 25 m зайн дахь газрын налуу, тооцооны амсар болон тээврийн хэрэгслийн хязгаараар ангилсан, заагч нүдний налууг уншина. Ажиллагаа налуугийн торыг бичдэггүй тул харагдац үүнийг тооцооны өөрийн функцээр ажиллагааны өөрийн рельеф дээр тооцоолдог. Дугаартаа одтой цооног эсвэл суваг нь газрынхаа аль ч байршил эдгээр хязгаарыг хангаагүй ч хадгалагдсан; түүний дэлгэрэнгүйд амсрын налуу, тээврийн хэрэгсэл хүрдэг бол замын урт өгөгдөнө.',
        // The tier of a proposed hole
        'Tier': 'Түвшин', 'Target hole': 'Зорилтот цооног',
        'Near-miss hole: not a target': 'Зорилтод ойртсон газрын цооног: зорилт биш',
        'Best exploration hole: not a target': 'Хамгийн сайн хайгуулын цооног: зорилт биш',
        'Deposit-body hole: not a target': 'Ордын биетийн цооног: зорилт биш',
        'near miss, not a target': 'зорилтод ойртсон газар, зорилт биш',
        'deposit body, not a target': 'ордын биет, зорилт биш',
        'best exploration, not a target': 'хамгийн сайн хайгуул, зорилт биш',
        // The legend's line for each tier, led by the code its holes' ids carry
        'NM: near-miss hole, not a target': 'NM: зорилтод ойртсон газрын цооног, зорилт биш',
        'DB: deposit-body hole, through a deposit-hypothesis body that glows; not a target':
            'DB: гэрэлтэж буй ордын таамаглалын биетийг дайрах ордын биетийн цооног; зорилт биш',
        'EX: best exploration hole, not a target': 'EX: хамгийн сайн хайгуулын цооног, зорилт биш',
        // The body a deposit-body hole is aimed through
        'Deposit body': 'Ордын биет', 'Deposit body tested': 'Шалгах ордын биет',
        '{0}: {1}, Bayes factor {2} against barren ground': '{0}: {1}, хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор {2}',
        'Through the body': 'Биетийг дайрах хэсэг', '{0}–{1} m along the hole, {2} m inside': 'цооногийн дагуу {0}–{1} m, биет дотор {2} m',
        'Share of its deviated paths through the body': 'Биетийг дайрах хазайх чиглэлүүдийн хувь',
        'Other bodies crossed': 'Дайрах бусад биетүүд',
        'Proposed drill hole: not a target': 'Санал болгож буй өрмийн цооног: зорилт биш',
        'Ground tested': 'Шалгах газар',
        // Proposed trenches
        'Proposed trenches': 'Санал болгож буй сувгууд',
        "Proposed trenches are the programme trenches the drill calculations designed across each ground that reaches the surface: a target volume, a near miss (its id carries NM; ground that came near a target without becoming one, trenched whether or not a hole is also proposed into it), a shared surface anomaly (SA; shallow ground where at least two kinds of surface evidence argue for a target) or a deposit-hypothesis body that glows and comes within a trench's depth of the ground (DB; its leading deposit model's Bayes factor against barren ground at least 3, trenched whether or not a hole is also proposed through it). Near misses, shared anomalies and deposit bodies are not targets. Each is laid as a straight line across the strike of the structure near it where one is known, and dug as the terrain allows: a trench on gentle ground, a stepped trench on steeper ground, pits where it is too steep for a trench, nothing where it is too steep for pits. A ground whose strike is known may have several, laid parallel along it at the spacing of the stage of work while each adds enough to what the ones chosen before it tell; they are named after the first, with -2, -3 and so on in their order along the strike, and together test whether the ground continues along strike. The view cuts each into the ground as its design states it, in one brown, labelled with its id: every stretch dug as a trench a channel to the design's depth, its floor level and the design's width, its walls upright for their lowest 1.52 m and sloped above that as the design slopes them; every stretch dug as a stepped trench the same channel in level benches 5 m long with an upright step between them; every pit a square pit of the design's size; and the stretches dug neither way left as ground. Far off, where a channel is too narrow to see, a line along it in the same brown keeps its dug stretches in sight, ticked across at each bench and squared at each pit, over a wider band in a deposit body's colour where it opens that body. Hiding a trench gives the ground back. The calculation ranks the trenches by what they would settle, the information their channel samples would give about its competing interpretations, and its details give each one's dimensions, volume to dig, channel samples and, where prices are declared, cost. A deposit-body trench is proposed for what its channel samples would tell about its body's deposit models; where a hole-value run has valued it, its details give its class and value at the run's base rate of record and at each published base rate, and its cost, as a deposit-body hole's do. A planned trench is not a dug one: the brown channel is a plan, not a logged wall, and its target metres are predictions over the calculation's plausible models.":
            "Санал болгож буй сувгууд нь өрөмдлөгийн тооцоонуудын төлөвлөсөн хөтөлбөрийн сувгууд бөгөөд газрын гадаргад хүрдэг газар бүрийг хөндлөн огтолно: зорилтот эзлэхүүн, зорилтод ойртсон газар (дугаартаа NM агуулна; зорилт болоход ойртсон боловч болоогүй газар; түүн рүү цооног бас санал болгосон эсэхээс үл хамааран суваг гаргана), гадаргын хамтын аномали (SA; гадаргын нотолгооны дор хаяж хоёр төрөл зорилтын талд байгаа гүехэн газар) эсвэл гэрэлтэж буй, газрын гадаргаас сувгийн гүнд багтах ордын таамаглалын биет (DB; тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор нь 3-аас багагүй; түүгээр цооног бас санал болгосон эсэхээс үл хамааран суваг гаргана). Зорилтод ойртсон газар, хамтын аномали болон ордын биет нь зорилт биш. Суваг бүрийг ойролцоох бүтцийн суналын чиглэл мэдэгдэж байвал түүнийг хөндлөн огтлох шулуун шугамаар тавьж, рельефийн боломжоор ухна: зөөлөн налуутай газарт суваг, илүү эгц газарт шатлалтай суваг, суваг ухахад хэт эгц газарт шурф, шурф ухахад хэт эгц газарт юу ч ухахгүй. Суналын чиглэл нь мэдэгдэж буй газарт өмнө сонгосон сувгуудын өгөх мэдээлэлд суваг бүр хангалттай нэмэр оруулж байх хүртэл ажлын үе шатны зайгаар суналын дагуу зэрэгцээ хэд хэдэн суваг тавьж болно; тэдгээрийг эхний сувгийн дугаараар нэрлэж, суналын дагуух дарааллаар нь -2, -3 гэх мэтээр дугаарлах бөгөөд хамтдаа газар суналын дагуу үргэлжлэх эсэхийг шалгана. Харагдац суваг бүрийг зураг төсөлд нь заасны дагуу газарт ухаж, нэг хүрэн өнгөөр зурж, дугаараар нь тэмдэглэнэ: суваг хэлбэрээр ухах хэсэг бүр нь зураг төслийн гүн хүртэлх ховил бөгөөд ёроол нь тэгш, зураг төслийн өргөнтэй, хана нь доод 1.52 м-тээ босоо, түүнээс дээш зураг төслийн заасан налуугаар налуу; шатлалтай сувгаар ухах хэсэг бүр нь 5 м урт тэгш шатуудаар ухсан мөн ийм ховил бөгөөд шат хооронд босоо гишгүүртэй; шурф бүр нь зураг төслийн хэмжээтэй дөрвөлжин шурф; аль ч аргаар ухахгүй хэсгүүдийг газар хэвээр нь үлдээнэ. Холоос ховил нь харагдахааргүй нарийн үед түүний дагуух мөн тэр хүрэн шугам ухах хэсгүүдийг нь харуулж, шат бүрд хөндлөн зураас, шурф бүрд дөрвөлжин тэмдэгтэй, ордын биетийг нээх хэсэгтээ тухайн биетийн өнгөтэй илүү өргөн зурвас дээр зурагдана. Сувгийг нуувал газар буцаж харагдана. Тооцоо нь сувгуудыг тодруулах зүйлээр нь, тухайлбал ховилын дээж нь өрсөлдөгч тайлбаруудын тухай өгөх мэдээллээр нь эрэмбэлэх бөгөөд дэлгэрэнгүйд нь суваг бүрийн хэмжээс, ухах эзлэхүүн, ховилын дээжийн тоо, үнэ тодорхойлсон бол зардлыг өгнө. Ордын биетийн сувгийг ховилын дээж нь биетийн ордын загваруудын тухай өгөх мэдээллийн төлөө санал болгоно; цооногийн үнэ цэнийн ажиллагаа түүнийг үнэлсэн бол дэлгэрэнгүйд нь ордын биетийн цооногийнх шиг ажиллагааны үндсэн суурь давтамж болон хэвлэн нийтлэгдсэн суурь давтамж тус бүрээрх ангилал, үнэ цэнэ, мөн зардлыг өгнө. Төлөвлөсөн суваг нь ухсан суваг биш: хүрэн ховил нь төлөвлөгөө бөгөөд бүртгэсэн хана биш, түүний зорилтот метр нь тооцооны боломжит загварууд дээрх таамаглал юм.",
        'Proposed trench': 'Санал болгож буй суваг', 'Proposed trench: not a target': 'Санал болгож буй суваг: зорилт биш',
        'Tests': 'Шалгах зүйл', 'Target volume {0}': 'Зорилтот эзлэхүүн {0}',
        'Near miss {0}: not a target': 'Зорилтод ойртсон газар {0}: зорилт биш',
        'Shared surface anomaly {0}: not a target': 'Гадаргын хамтын аномали {0}: зорилт биш',
        // A deposit-body trench
        'Deposit body {0}: not a target': 'Ордын биет {0}: зорилт биш',
        'Proposed trench: deposit body, not a target': 'Санал болгож буй суваг: ордын биет, зорилт биш',
        'Exploration trench': 'Хайгуулын суваг', 'Not worth digging': 'Ухах үнэ цэнэгүй',
        'Not costed: no trench price declared': 'Зардал тооцоогүй: сувгийн үнэ тодорхойлоогүй',
        'Continuity trench: its body is valued with its first trench': 'Үргэлжлэлийн суваг: биетийг эхний сувгаар нь үнэлнэ',
        'Valued at': 'Үнэлгээний суурь',
        'The low published base rate': 'Хэвлэн нийтлэгдсэн суурь давтамжийн бага утга',
        'The high published base rate': 'Хэвлэн нийтлэгдсэн суурь давтамжийн өндөр утга',
        'Across the body': 'Биетийг хөндлөн огтлох хэсэг',
        '{0} m dug or pitted across its own cells': 'өөрийн нүднүүдийг хөндлөн {0} m суваг эсвэл шурфаар ухна',
        'Deposit-body hole through it': 'Түүнийг дайрах ордын биетийн цооног',
        '{0} of {1}, by what it would settle': '{1}-ээс {0}-р, тодруулах мэдээллээрээ',
        // A ground's further trenches along its strike
        "{0} of {1}, by what it adds to its ground's trenches chosen before it": '{1}-ээс {0}-р, газрынхаа өмнө сонгосон сувгуудад нэмэх мэдээллээрээ',
        'Along strike': 'Суналын дагуу',
        'Trench {0} of {1} along the strike of {2}, {3} m from {4}': '{2}-ийн суналын дагуух {1} сувгаас {0}-р суваг, {4}-ээс {3} m',
        'The first of {0} trenches along the strike of {1}: {2}': '{1}-ийн суналын дагуух {0} сувгийн эхнийх: {2}',
        'Added information': 'Нэмэх мэдээлэл',
        "{0} ± {1} nats beyond its ground's trenches chosen before it": 'газрынхаа өмнө сонгосон сувгуудаас гадна {0} ± {1} нат',
        'Evidence agreeing': 'Тохирч буй нотолгоо', 'IP sections': 'ӨТ огтлолууд', 'Soil anomalies': 'Хөрсний аномали', 'Mapped veins': 'Зурагласан судал',
        'Strike': 'Суналын чиглэл', '{0}° ({1})': '{0}° ({1}-ээр)',
        'the declared plane': 'тодорхойлсон хавтгай', 'the measured attitudes': 'хэмжсэн уналын элементүүд',
        'the mapped traces': 'зурагласан шугамууд', "the ground's own shape": 'газрын өөрийн хэлбэр',
        'Dug as': 'Ухах арга', '{0} m trench': '{0} m суваг', '{0} m stepped trench': '{0} m шатлалтай суваг', '{0} pits': '{0} шурф',
        '{0} m too steep to dig': '{0} m ухахад хэт эгц', 'shortened {0} m at its ends': 'төгсгөлүүдээс {0} m богиносгосон',
        'Volume to dig': 'Ухах эзлэхүүн', 'Channel samples': 'Ховилын дээж', 'No cost declared': 'Зардал тодорхойлоогүй',
        'Information': 'Мэдээлэл', '{0} ± {1} nats about the competing interpretations': 'өрсөлдөгч тайлбаруудын тухай {0} ± {1} нат',
        'Expected target': 'Хүлээгдэж буй зорилт', '{0} m, P10–P90 {1}–{2} m': '{0} m, P10–P90 нь {1}–{2} m',
        'Share crossing target': 'Зорилтыг огтлох хувь', 'Steepest ground': 'Хамгийн их налуу',
        'wholly beyond the depth of investigation; not drawn': 'бүхэлдээ судалгааны гүнээс доор; зураагүй',
        '{0}: no shell in this model': '{0}: энэ загварт ийм биет үүсээгүй',
        // Drill logs and details
        'Drillhole log channel': 'Цооногийн өгөгдлийн давхарга', 'Hole status': 'Цооногийн төлөв',
        'No value recorded / gap': 'Утга бүртгэгдээгүй / завсар',
        'recorded descriptions / categories': 'бүртгэгдсэн тодорхойлолт / ангилал', 'Current drill hole': 'Одоогийн өрмийн цооног', 'Historical drill hole': 'Түүхэн өрмийн цооног',
        'Inversion body': 'Урвуу бодлогын биет', 'Mapped feature': 'Зурагласан объект',
        'Tube width is a display symbol, not the physical borehole diameter.': 'Хоолойн өргөн нь зөвхөн тэмдэг бөгөөд цооногийн бодит диаметр биш.',
        'Depth': 'Гүн', 'Easting': 'Зүүн координат', 'Northing': 'Хойд координат', 'Azimuth deg': 'Азимут, град', 'Dip deg': 'Налуу, град',
        'Type': 'Төрөл', 'Source': 'Эх сурвалж', 'Volume m3': 'Эзлэхүүн м3', 'Length m': 'Урт м', 'Width m': 'Өргөн м', 'Height m': 'Өндөр м',
        'Top m below ground': 'Орой, газраас доош м', 'Base m below ground': 'Ёроол, газраас доош м',
        'Body / part': 'Биет / хэсэг', 'Test hole': 'Шалгах цооног',
        'Geometric axis deg': 'Геометрийн тэнхлэг, град', 'L:W': 'У:Ө', 'Mag dir': 'Соронзлолын чиглэл', 'Transverse ratio': 'Хөндлөн харьцаа', 'cut': 'тасалсан',
        'Unknown': 'Тодорхойгүй', 'Click a hole, body or mapped feature to see its details.': 'Дэлгэрэнгүйг харахын тулд цооног, биет эсвэл зурагласан объект дээр дарна уу.',
        'Assays': 'Шинжилгээ', 'No records': 'Бүртгэл алга', 'Samples': 'Дээж', 'Recorded peaks': 'Бүртгэгдсэн оргил утгууд',
        'Element': 'Элемент', 'Peak': 'Оргил утга', 'No results recorded': 'Үр дүн бүртгэгдээгүй', 'Geology log ({0})': 'Геологийн бүртгэл ({0})',
        'Rock and mineralization': 'Чулуулаг ба эрдэсжилт', 'No description': 'Тодорхойлолт алга', 'Samples ({0})': 'Дээж ({0})', 'Sample': 'Дээж', 'chem.': 'хим.',
        'Display trajectory': 'Харуулах замнал', 'Position basis': 'Байрлалын үндэслэл', 'Elevation basis': 'Өндрийн үндэслэл',
        'Survey / trajectory source': 'Хэмжилт / замналын эх сурвалж', 'Display north reference': 'Харуулах хойд зүгийн суурь',
        'Evidence role': 'Нотолгооны үүрэг', 'Qualification': 'Үнэлгээ', 'Canonical scientific contract': 'Шинжлэх ухааны үндсэн гэрээ',
        'Source and scientific metadata': 'Эх сурвалж ба шинжлэх ухааны мета өгөгдөл', 'Source and qualification': 'Эх сурвалж ба үнэлгээ',
        // The words the runs record of a layer, a model or a hole that its details write as they
        // are: an evidence role, a decision use, a depth-of-investigation state, a north reference,
        // and the sentences the pipeline writes the same for every hole of a kind.
        'observation': 'ажиглалт', 'derived': 'тооцоолж гаргасан', 'model_prediction': 'загварын таамаг', 'interpretation': 'тайлал',
        'design_assumption': 'төслийн таамаглал', 'plan': 'төлөвлөгөө', 'geological_support': 'геологийн дэмжлэг',
        'optical_context': 'оптик дэвсгэр', 'terrain_context': 'газрын гадаргын дэвсгэр',
        'eligible': 'шийдвэрт ашиглаж болно', 'diagnostic_only': 'зөвхөн оношилгоонд', 'support_evidence_only': 'зөвхөн дэмжих нотолгоо',
        'computed': 'тооцоолсон', 'failed': 'амжилтгүй', 'disabled': 'унтраасан', 'grid': 'торын',
        "planned straight path at the design's grid azimuth and dip; not drilled": 'төслийн торын азимут ба налуугаар төлөвлөсөн шулуун зам; өрөмдөөгүй',
        'planned design; no survey': 'төлөвлөсөн төсөл; хэмжилтгүй',
        "the design's collar RL in its run (rl_m)": 'ажиллагаанд бүртгэсэн төслийн амсрын өндөр (rl_m)',
        "the view's terrain (the run records no collar RL)": 'харагдацын газрын гадарга (ажиллагаа амсрын өндөр бүртгээгүй)',
        "No downhole survey: the nominal straight path the drilling specification's calculation spreads its plausible positions around.":
            'Цооногийн доторх хэмжилтгүй: өрөмдлөгийн тодорхойлолтын тооцоо боломжит байрлалуудаа тойруулан тараадаг нэрлэсэн шулуун зам.',
        "No downhole survey: the collar's azimuth and dip only.": 'Цооногийн доторх хэмжилтгүй: зөвхөн амсрын азимут ба налуу.',
        'Depth never recorded: no register, map or sample gives how deep the hole went, so it is drawn as its collar only, with nothing below the ground.':
            'Гүн хэзээ ч бүртгэгдээгүй: ямар ч бүртгэл, зураг, дээж цооног хэр гүн орсныг заадаггүй тул зөвхөн амсрыг нь зурж, газраас доош юу ч зураагүй.',
        'DC and IP fits reached their target; IP judged against its reference-model DOI.': 'Тогтмол гүйдэл ба ӨТ-ийн тохирол зорилтдоо хүрсэн; ӨТ-г жишиг загварын судалгааны гүнээр үнэлсэн.',
        'DC and IP fits reached their target; IP judged against its sensitivity DOI.': 'Тогтмол гүйдэл ба ӨТ-ийн тохирол зорилтдоо хүрсэн; ӨТ-г мэдрэмжийн судалгааны гүнээр үнэлсэн.',
        'DC and IP fits reached their target; IP DOI computed.': 'Тогтмол гүйдэл ба ӨТ-ийн тохирол зорилтдоо хүрсэн; ӨТ-ийн судалгааны гүнийг тооцоолсон.',
        'DC fit reached its target; resistivity judged against its reference-model DOI.': 'Тогтмол гүйдлийн тохирол зорилтдоо хүрсэн; хувийн эсэргүүцлийг жишиг загварын судалгааны гүнээр үнэлсэн.',
        'DC fit reached its target; resistivity judged against its sensitivity DOI.': 'Тогтмол гүйдлийн тохирол зорилтдоо хүрсэн; хувийн эсэргүүцлийг мэдрэмжийн судалгааны гүнээр үнэлсэн.',
        'Complete model qualification is unrecorded; inspection only.': 'Загварын бүрэн үнэлгээ бүртгэгдээгүй; зөвхөн үзэхэд.',
        'Recorded decision-use state is unknown; inspection only.': 'Бүртгэсэн шийдвэрт ашиглах төлөв тодорхойгүй; зөвхөн үзэхэд.',
        'Logged display extent': 'Бүртгэлийн харуулах урт', 'Local X': 'Дотоод X', 'Local Y': 'Дотоод Y', 'Spatial basis': 'Орон зайн үндэслэл',
        'Illustrative local metres; no authoritative collar or licence alignment': 'Жишээ дотоод метр; баталгаат амсар эсвэл тусгай зөвшөөрлийн уялдаа алга',
        'Display extent basis': 'Харуулах уртын үндэслэл', 'Recorded log coverage, not an end-of-hole declaration': 'Бүртгэлийн хамрах хүрээ, цооногийн төгсгөлийн мэдэгдэл биш',
        'Dip': 'Налуу', 'Rig': 'Өрмийн машин', 'Reported drilled length': 'Мэдээлсэн өрөмдсөн урт', 'Target interval': 'Зорилтот интервал',
        'CRS': 'Координатын систем', 'LOCAL metres — CRS unknown': 'ДОТООД метр — координатын систем тодорхойгүй', 'Relative Z (not RL)': 'Харьцангуй Z (өндөр биш)',
        'Relative origin; RL and vertical datum unknown': 'Харьцангуй эхлэл; өндөр ба босоо суурь тодорхойгүй', 'Vertical depth': 'Босоо гүн',
        'Year': 'Он', 'Area': 'Талбай', 'Occurrence': 'Илрэл', 'Line': 'Шугам', 'Station': 'Цэг',
        'Updated model intervals': 'Шинэчилсэн загварын интервалууд', 'Model': 'Загвар', 'Downhole depth': 'Цооногийн дагуух гүн',
        'Above selected threshold': 'Сонгосон босгоос дээш', 'Drill hole': 'Өрмийн цооног', 'Committed design': 'Батлагдсан төсөл',
        'Retained drill path': 'Хадгалсан өрмийн зам', 'Proposed': 'Төлөвлөсөн', 'Planned drill hole': 'Төлөвлөсөн өрмийн цооног', 'Collar details': 'Амсрын мэдээлэл',
        'Volume': 'Эзлэхүүн', 'Length': 'Урт', 'Width': 'Өргөн', 'Height': 'Өндөр', 'Top depth': 'Оройн гүн', 'Base depth': 'Ёроолын гүн',
        'Geometric long-axis bearing': 'Геометрийн урт тэнхлэгийн чиглэл', 'Geometric axis inclination': 'Геометрийн тэнхлэгийн налуу',
        'Magnetic inclination': 'Соронзон налалт', 'Magnetic declination': 'Соронзон хазайлт',
        'centroid basis': 'Төвийн үндэслэл', 'orientation basis': 'Чиглэлийн үндэслэл', 'orientation basis description': 'Чиглэлийн үндэслэлийн тайлбар',
        'Threshold': 'Босго', 'unit unknown': 'нэгж тодорхойгүй', 'Intended physical unit': 'Зорилтот физик нэгж', 'Calibration': 'Тохируулга',
        'Pending: stored value × {0} + {1}; raw values retained': 'Хүлээгдэж буй: хадгалсан утга × {0} + {1}; анхны утгуудыг хадгалсан',
        'Surface': 'Гадарга', 'Display cell': 'Харуулах нүд', 'Surface limits': 'Гадаргын хязгаар', 'Fit': 'Тохирол', 'DOI state': 'Судалгааны гүний төлөв',
        'Contouring grid': 'Контурласан тор', 'Model smoothing': 'Загварын тэгшитгэл', 'Surface smoothing': 'Гадаргын тэгшитгэл',
        "{0} times finer than the model's cells, interpolated linearly between their centres": 'Загварын нүднээс {0} дахин нарийн, нүдний төвүүдийн хооронд шугаман интерполяцласан',
        "The model's own cells": 'Загварын өөрийн нүднүүд',
        'Gaussian, σ = {0} × cell size, before contouring': 'Контурлахаас өмнө Гауссын шүүлтүүр, σ = {0} × нүдний хэмжээ',
        'None: the model as inverted': 'Байхгүй: урвуу бодлогын загвар хэвээр',
        '{0} Taubin iterations, pass band {1}': 'Таубины шүүлтүүрийн {0} давталт, нэвтрүүлэх зурвас {1}',
        'None: left as contoured': 'Байхгүй: контурласан хэвээр',
        'Decision use': 'Шийдвэрт ашиглах', 'Decision basis': 'Шийдвэрийн үндэслэл', 'Status': 'Төлөв',
        'Excluded from planning — diagnostic model': 'Төлөвлөлтөөс хассан — оношилгооны загвар', 'Exclusion reason': 'Хассан шалтгаан', 'Planning': 'Төлөвлөлт',
        'Components': 'Бүрэлдэхүүн хэсэг', 'DOI coverage': 'Судалгааны гүнд хамрагдсан хувь',
        // How certain a body is, and where a magnetic and a chargeable body coincide
        "One level of each quantity of a model is shown at a time: ticking a level hides the others.": "Загварын хэмжигдэхүүн бүрийн нэг түвшинг нэг удаад харуулна: түвшинг сонгоход бусад нь нуугдана.", 'How certain each body is': 'Биет бүр хэр тодорхой вэ',
        // Deposit hypotheses: the bodies a run ranked, the deposit models of the catalogue
        // (config/methodology/deposit_models.json) and the deposit maps
        'Deposit hypotheses': 'Ордын таамаглал', 'deposit hypotheses': 'ордын таамаглал',
        'Deposit-hypothesis body': 'Ордын таамаглалын биет', 'Deposit-hypothesis bodies': 'Ордын таамаглалын биетүүд',
        'weight {0}': 'жин {0}', 'no deposit model ranked': 'ордын загвар эрэмбэлэгдээгүй',
        'Outside the detail areas': 'Нарийвчилсан талбайнуудаас гадна',
        "{0} of {1} in its area, by its leading deposit model's Bayes factor against barren ground":
            '{1}-ээс {0}-р, талбайдаа, тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактороор',
        'Leading deposit model': 'Тэргүүлэх ордын загвар', 'Bayes factor against barren ground': 'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор',
        // A hole's stretches inside the deposit-hypothesis bodies (scene_deposits.hole_crossings)
        'Inside deposit bodies': 'Ордын биетийн доторх хэсэг', 'Colour': 'Өнгө',
        '{0} of {1} in its area': 'талбайдаа {1}-ээс {0}-р',
        "Hole interval inside a deposit body, in the body's colour": 'Ордын биетийн доторх цооногийн интервал, биетийн өнгөөр',
        "Where a drill hole passes through a deposit-hypothesis body, that stretch of the hole is drawn thicker, in the body's colour with a dark rim, through the body's surface, while the body is shown. A stretch is found as the deposit check finds it: a sample every 2 m down the hole's drawn path is inside the body where it lies in one of the body's own cells (inside its footprint between its top and base where the run recorded no cells), and a stretch runs from the top of its first sample inside to the base of its last. Each hole's details list its stretches with the body's rank, id and leading deposit model.":
            'Өрмийн цооног ордын таамаглалын биетийг дайран гарсан газарт цооногийн тэр хэсгийг биет харагдаж байх үед биетийн өнгөөр, бараан хүрээтэй, илүү бүдүүн, биетийн гадаргуугаар нэвтрүүлэн зурсан. Хэсгийг ордын шалгалтын адилаар олно: цооногийн зурсан замын дагуу 2 m тутамд авсан дээж биетийн өөрийн нүднүүдийн аль нэгэнд (ажиллагаа нүд бүртгээгүй бол биетийн талбай дотор, оройгоос ёроолын хооронд) байвал биет дотор гэж үзэж, хэсэг нь дотор байгаа эхний дээжийн оройгоос сүүлчийн дээжийн ёроол хүртэл үргэлжилнэ. Цооног бүрийн дэлгэрэнгүйд хэсгүүдийг биетийн эрэмбэ, дугаар, тэргүүлэх ордын загвартай нь жагсаасан.',
        'Relative weight': 'Харьцангуй жин', 'Ranked first': 'Нэгдүгээр эрэмбэтэй',
        // How a deposit-hypothesis body glows, by its band of evidence
        'Evidence (Kass and Raftery, 1995)': 'Нотолгоо (Касс ба Рафтери, 1995)',
        "barren ground ranked first": "хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй",
        "barren ground first, weight {0}": "хүдэржилтгүй чулуулаг нэгдүгээрт, жин {0}",
        "next {0}": "дараа нь {0}",
        "barren ({0} next)": "хүдэржилтгүй (дараа нь {0})",
        "Deposit type (colour)": "Ордын төрөл (өнгө)",
        "Evidence (white glow)": "Нотолгоо (цагаан гэрэлтэлт)",
        "below 3: no glow": "3-аас бага: гэрэлтэхгүй",
        "The white glow is the leading deposit model's Bayes factor against barren ground (Kass and Raftery, 1995), whatever the colour.": "Цагаан гэрэлтэлт нь өнгөнөөс үл хамааран тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор юм (Касс ба Рафтери, 1995).",
        "Barren ground ranked first": "Хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй",
        // How a deposit body is drawn, in its details: solid whether it glows or not (the owner's
        // request of 9 December 2026), drafts.
        "Solid, as every deposit body is.": "Ордын бүх биетийн адил цул.",
        "In its leading deposit model's colour.": "Тэргүүлэх ордын загварынх нь өнгөөр.",
        "Filled in its leading deposit model's colour, the dot on its label's, while Colour bodies by deposit model, under Display, is on, as it is when the page opens, and otherwise in the colour of what was measured, {0}.": "Харагдац хэсгийн «Биетүүдийг ордын загвараар будах» асаалттай үед (хуудас нээгдэхэд асаалттай байдаг) шошгон дээрх цэгийн адил тэргүүлэх ордын загварынх нь өнгөөр, бусад үед юу хэмжсэний өнгөөр ({0}) будна.",
        "Its run ranks barren ground above every deposit model, so barren ground is the likelier, which its label says; it glows by its Bayes factor all the same.": "Ажиллагаа нь хүдэржилтгүй чулуулгийг ордын бүх загвараас дээгүүр эрэмбэлсэн тул хүдэржилтгүй чулуулаг нь илүү магадлалтай бөгөөд үүнийг шошго нь заана; гэсэн ч Байесийн фактороороо гэрэлтэнэ.",
        "Barren ground ranked first, drawn as the rest: {0}, {1} of them glowing": "Хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй, бусдын адил зурсан: {0}, үүнээс {1} нь гэрэлтэнэ",
        "Each labelled with its rank in its area, its leading deposit model, and that model's Bayes factor against barren ground (BF) with its band of evidence, and with its name too where bodies of equal evidence share a rank and model; the models' weights, and whether the run ranks barren ground first, are in each body's details. A body too weak to glow is labelled only while the pointer rests on it or its details are open, or while Label everything, under Display, is on. Drawn solid whether they glow or not; the shells of their inversions open hidden, a tick away.": "Тус бүрийг талбай дахь эрэмбэ, тэргүүлэх ордын загвар, тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор (BF), нотолгооны зэрэглэлээр нь, ижил нотолгоотой биетүүд нэг эрэмбэ, нэг загвартай бол мөн нэрээр нь нэрлэсэн; загваруудын жин, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн эсэхийг биет бүрийн дэлгэрэнгүй өгнө. Гэрэлтэхгүй биетийг заагч дээр нь байх, дэлгэрэнгүй нь нээлттэй байх эсвэл Харагдац хэсгийн «Бүгдийг шошголох» асаалттай үед л шошголно. Гэрэлтдэг эсэхээс үл хамааран цул; тэдгээрийн урвуу бодлогын бүрхүүлүүд нуугдсан байдлаар нээгдэх бөгөөд нэг товшилтоор харагдана.",
        // A deposit body filled in its measured quantity's colour, its deposit model on its label's
        // dot (the owner's choice of 7 December 2026); drafts.
        'Colour bodies by deposit model': 'Биетүүдийг ордын загвараар будах',
        'Label everything': 'Бүгдийг шошголох',
        "Off: a deposit-hypothesis body too weak to glow is named only while the pointer rests on it or its details are open.": "Унтраасан үед: гэрэлтэхгүй ордын таамаглалын биетийг заагч дээр нь байх эсвэл дэлгэрэнгүй нь нээлттэй үед л нэрлэнэ.",
        "Off: each deposit-hypothesis body is filled in the colour of the quantity it was found in, and its leading deposit model's colour is the dot on its label.": "Унтраасан үед: ордын таамаглалын биет бүрийг олдсон хэмжигдэхүүнийх нь өнгөөр будах ба тэргүүлэх ордын загварынх нь өнгө шошгон дээрх цэг болно.",
        'Measured quantity (fill)': 'Хэмжсэн хэмжигдэхүүн (будаг)',
        'Deposit type (dot on the label)': 'Ордын төрөл (шошгон дээрх цэг)',
        'Magnetic susceptibility or magnetisation': 'Соронзон мэдрэх чадвар эсвэл соронзлол',
        'Resistivity or conductivity': 'Хувийн цахилгаан эсэргүүцэл эсвэл цахилгаан дамжуулах чанар',
        "Filled in the colour of the quantity each was found in, one colour for each quantity and not by value. Colour bodies by deposit model, under Display, fills them in their models' colours instead.": "Тус бүрийг олдсон хэмжигдэхүүнийх нь өнгөөр будсан, хэмжигдэхүүн бүрт нэг өнгө, утгаар нь биш. Харагдац хэсгийн «Биетүүдийг ордын загвараар будах» нь оронд нь загваруудынх нь өнгөөр будна.",
        "Proposed trench: planned, not dug": "Санал болгож буй суваг: төлөвлөсөн, ухаагүй",
        "Cut into the ground at the design's depth and width, its walls upright for their lowest 1.52 m, pits as square pits, nothing where nothing is dug; far off a line along what is dug, ticked at each bench and squared at each pit. Labelled with its id.": "Зураг төслийн гүн ба өргөнөөр газарт ухсан, хана нь доод 1.52 м-тээ босоо, шурфууд нь дөрвөлжин шурф, юу ч ухахгүй хэсэгт юу ч зураагүй; холоос ухах хэсгийн дагуух шугамтай, шат бүрд хөндлөн зураас, шурф бүрд дөрвөлжин тэмдэгтэй. Дугаараар нь тэмдэглэсэн.",
        "Planned, not dug": "Төлөвлөсөн, ухаагүй",
        "Trench and stepped trench": "Суваг ба шатлалтай суваг",
        "{0} m deep, {1} m wide at the floor and {2} m at the ground": "{0} m гүн, ёроолдоо {1} m, газрын гадаргад {2} m өргөн",
        "Pits": "Шурфууд",
        "{0} m square, {1} m deep": "{0} m дөрвөлжин, {1} m гүн",
        "Cut into the ground at the design's dimensions, in one colour; a dashed line where nothing is dug": "Зураг төслийн хэмжээсээр газарт ухсан, нэг өнгөөр; юу ч ухахгүй хэсэгт тасархай шугам",
        "Dimensions from": "Хэмжээсийн эх сурвалж",
        "the run's trench settings": "ажиллагааны сувгийн тохиргоо",
        "the standard's trench defaults: the run recorded no trench settings": "стандартын сувгийн анхдагч утгууд: ажиллагаа сувгийн тохиргоо бүртгээгүй",
        'a Bayes factor below 3, not worth more than a bare mention: no glow': '3-аас бага Байесийн фактор, дурдахаас цаашгүй: гэрэлтэхгүй',
        'positive, a Bayes factor of 3 to 20: faint glow': 'эерэг, Байесийн фактор 3-аас 20: бүдэг гэрэлтэлт',
        'strong, a Bayes factor of 20 to 150: bright glow': 'хүчтэй, Байесийн фактор 20-оос 150: тод гэрэлтэлт',
        'very strong, a Bayes factor above 150: brightest glow': 'маш хүчтэй, Байесийн фактор 150-аас их: хамгийн тод гэрэлтэлт',
        "Deposit-hypothesis bodies are the bodies a deposit-hypotheses run ranked: each the body inventory's base body of a magnetic model or a joint 3-D IP chargeability fit (its interpretable cells at or above the model's 90th percentile, or the model's floor where that is higher), found in the same model of this view's runs and drawn only where it holds the footprint and depths the run recorded, contoured on its cells as a coincidence volume is. Each is labelled with its rank in its area, its leading deposit model, that model's Bayes factor against barren ground (BF) and the band of its evidence (very strong, strong, positive or weak, the bands of the glow below), and where bodies of equal evidence share a rank and model, so that two labels would read the same, with its name too, as the list and its details name it; the models' weights, and whether its run ranks barren ground first with barren ground's weight, are in its details. In each area the bodies are ranked by their leading deposit model's Bayes factor against barren ground, highest first, equal factors sharing a rank; the bodies the run assigned to no area are ranked among themselves. Every body is shown when the page opens, solid whether it glows or not. Its colour can say what was measured: each is filled in the colour of the quantity of the model it was found in, chargeability yellow and magnetic susceptibility or magnetisation red (resistivity or conductivity green), one colour for each quantity and not by value. Its deposit type is the dot on its label, in its leading deposit model's colour, which the legend and the layer tree give too; Colour bodies by deposit model, under Display, fills the bodies in their models' colours instead, and is on when the page opens. Its white glow says how strong the evidence is, by that model's Bayes factor against barren ground: no glow below 3, a faint glow from 3 to 20 (positive evidence on the scale of Kass and Raftery, 1995), a bright glow from 20 to 150 (strong) and the brightest above 150 (very strong). A body the run ranks barren ground first for, barren ground likelier than every deposit model, is drawn as the rest are and glows by the same rule; its details say barren ground is first. A body that glows is labelled always, and one too weak to glow only while the pointer rests on it, while its details are open or while Label everything, under Display, is on; where the labels crowd, the label of a body whose run ranks barren ground first gives way to the others, and the card the pointer shows over a body names it. The glow is presentation only: its white lies on the body and in a halo about fifteen pixels wide around it on the screen, and is no part of the data. A Bayes factor says how many times likelier the body's evidence is under the model than under a barren rock unit, by the catalogue's drafted likelihoods alone; a relative weight is conditional on those likelihoods and the licence's priors. Neither is the probability that a deposit exists. The bodies are drawn so whatever the shell opacity. A body is a piece of a shell of the inversion it was found in, so the two occupy the same ground: the page opens with the bodies shown and their inversions' shells hidden, and a shell switched on is drawn solid.": "Ордын таамаглалын биетүүд нь ордын таамаглалын ажиллагааны эрэмбэлсэн биетүүд: тус бүр нь соронзон загвар эсвэл хамтарсан 3D ӨТ-ийн цэнэглэгдэх чадварын тохирлын биетийн бүртгэлийн үндсэн биет (загварын 90-р перцентиль, эсвэл түүнээс өндөр бол загварын доод хязгаараас дээш тайлбарлах боломжтой нүднүүд) бөгөөд энэ харагдацын ажиллагаануудын мөн тэр загвараас олж, ажиллагааны бүртгэсэн ул мөр ба гүнтэй таарсан тохиолдолд л зурж, давхцлын эзлэхүүний адил нүднүүд дээр нь контурласан. Тус бүрийг талбай дахь эрэмбэ, тэргүүлэх ордын загвар, тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор (BF), нотолгооны зэрэглэлээр нь (доорх гэрэлтэлтийн зэрэглэлүүд: маш хүчтэй, хүчтэй, эерэг эсвэл сул) нэрлэсэн бөгөөд ижил нотолгоотой биетүүд нэг эрэмбэ, нэг загвартай тул хоёр шошго адилхан уншигдах бол жагсаалт болон дэлгэрэнгүйд нэрлэдгээр нь мөн нэрээр нь нэрлэнэ; загваруудын жин, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн эсэх, хүдэржилтгүй чулуулгийн жинг дэлгэрэнгүй нь өгнө. Талбай бүрт биетүүдийг тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактороор нь ихээс бага руу эрэмбэлж, ижил факторууд нэг эрэмбэ хуваалцана; ажиллагаа аль ч талбайд хамааруулаагүй биетүүдийг хооронд нь эрэмбэлнэ. Хуудас нээгдэхэд бүх биет гэрэлтдэг эсэхээс үл хамааран цул харагдана. Өнгө нь юу хэмжсэнийг заах боломжтой: биет бүрийг олдсон загварынх нь хэмжигдэхүүний өнгөөр будна, цэнэглэгдэх чадварыг шараар, соронзон мэдрэмж эсвэл соронзлолыг улаанаар (хувийн цахилгаан эсэргүүцэл эсвэл цахилгаан дамжуулах чанарыг ногооноор), хэмжигдэхүүн бүрт нэг өнгө, утгаар нь биш. Ордын төрөл нь шошгон дээрх тэргүүлэх ордын загварынх нь өнгөтэй цэг бөгөөд тэмдэглэгээ ба давхаргын мод мөн үүнийг өгнө; Харагдац хэсгийн «Биетүүдийг ордын загвараар будах» нь биетүүдийг оронд нь загваруудынх нь өнгөөр будах бөгөөд хуудас нээгдэхэд асаалттай байна. Цагаан гэрэлтэлт нь нотолгоо хэр хүчтэйг тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактороор заана: 3-аас доош гэрэлтэхгүй, 3-аас 20 бүдэг гэрэлтэлт (Касс ба Рафтерийн (1995) хуваарьт эерэг нотолгоо), 20-оос 150 тод гэрэлтэлт (хүчтэй), 150-аас дээш хамгийн тод (маш хүчтэй). Ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн, өөрөөр хэлбэл хүдэржилтгүй чулуулаг ордын бүх загвараас илүү магадлалтай биетийг бусдын адил зурж, мөн дүрмээр гэрэлтүүлнэ; хүдэржилтгүй чулуулаг нэгдүгээрт гэдгийг дэлгэрэнгүй нь заана. Гэрэлтдэг биетийг үргэлж, гэрэлтэхгүй биетийг зөвхөн заагч дээр нь байх, дэлгэрэнгүй нь нээлттэй байх эсвэл Харагдац хэсгийн «Бүгдийг шошголох» асаалттай үед шошголно; шошгууд бөөгнөрсөн газарт ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн биетийн шошго бусдад байраа тавьж өгөх бөгөөд заагчийг биет дээр байлгахад гарах карт түүнийг нэрлэнэ. Гэрэлтэлт нь зөвхөн дүрслэл: түүний цагаан өнгө биет дээр болон дэлгэц дээр биетийг тойрсон арван тав орчим пикселийн өргөнтэй гэрэлт хүрээнд байх бөгөөд өгөгдлийн хэсэг биш. Байесийн фактор нь биетийн нотолгоо хүдэржилтгүй чулуулгийн нэгжээс тухайн загварын дор хэд дахин илүү магадлалтайг зөвхөн каталогийн төсөл үнэний хувь бүхий функцуудаар хэлнэ; харьцангуй жин нь эдгээр функц ба тусгай зөвшөөрлийн априори магадлалаас хамаарна. Аль нь ч орд байх магадлал биш. Биетүүдийг биетийн тод байдлаас үл хамааран ингэж зурна. Биет нь олдсон урвуу бодлогынхоо бүрхүүлийн нэг хэсэг тул хоёулаа нэг газрыг эзэлнэ: хуудас нээгдэхэд биетүүд харагдаж, тэдгээрийн урвуу бодлогын бүрхүүлүүд нуугдсан байх ба асаасан бүрхүүлийг цул зурна.",
        'Deposit models': 'Ордын загварууд', 'reference (1)': 'жишиг (1)', 'Drawn from': 'Эх биет',
        // A deposit-hypothesis body's size and depth (scene_inspection.ts depositSize).
        'Size and depth': 'Хэмжээ ба гүн', 'Mean vertical thickness': 'Дундаж босоо зузаан',
        'Plan length': 'Дээрээс харсан урт', 'Plan width': 'Дээрээс харсан өргөн', 'Long-axis bearing': 'Урт тэнхлэгийн чиглэл',
        'None: nearly round in plan': 'Байхгүй: дээрээс харахад бараг дугуй', 'Reading': 'Тайлбар',
        "The size of a geophysical anomaly on the model's cells, not of an orebody; no tonnage is given.":
            'Загварын нүдэн дээрх геофизикийн аномалийн хэмжээ бөгөөд хүдрийн биетийнх биш; тоннаж өгөхгүй.',
        'Deposit-hypotheses run': 'Ордын таамаглалын ажиллагаа', 'Target': 'Зорилт',
        // A feature's details: its essentials, the rest behind More (scene_inspection.ts), and a
        // deposit-hypothesis body's essentials (depositEssentials), 3 December 2026; drafts.
        'More': 'Бусад мэдээлэл', 'How it is drawn': 'Хэрхэн зурсан', 'Model and fit': 'Загвар ба тохирол',
        'Barren ground': 'Хүдэржилтгүй чулуулаг', '{0}, ranked first': '{0}, нэгдүгээр эрэмбэтэй', 'Evidence': 'Нотолгоо',
        'Bayes factor {0} ({1})': 'Байесийн фактор {0} ({1})',
        'weak': 'сул', 'positive': 'эерэг', 'strong': 'хүчтэй', 'very strong': 'маш хүчтэй',
        'no glow': 'гэрэлтэхгүй', 'faint glow': 'бүдэг гэрэлтэлт', 'bright glow': 'тод гэрэлтэлт', 'brightest glow': 'хамгийн тод гэрэлтэлт',
        '{0} of {1} in {2}': '{2} талбайд {1}-ээс {0}-р', '{0} of {1} outside the detail areas': 'Нарийвчилсан талбайнуудаас гадна {1}-ээс {0}-р',
        'ranked in {0}': '{0} талбайд эрэмбэлэгдсэн', 'ranked outside the detail areas': 'нарийвчилсан талбайнуудаас гадна эрэмбэлэгдсэн',
        'Depth below ground': 'Газраас доошх гүн', 'Size': 'Хэмжээ', '{0}–{1} m, top to base': '{0}–{1} m, оройгоос ёроол хүртэл',
        '{0} m, mean vertical': '{0} m, дундаж босоо',
        // A piece of a shell's drawn solid, picked (scene_inspection bodyDetails).
        'Piece {0} of {1}': 'Тусдаа хэсэг {0} ({1}-ээс)', 'Measured on': 'Хэмжилтийн суурь',
        'The {0} model cells of {1} m whose centres the piece encloses, as drawn inside the depth of investigation': 'Хэсгийн дотор төв нь орших {1} m-ийн загварын {0} нүд, судалгааны гүнд зурсан байдлаар',
        "Not measured: the piece is thinner than a model cell and encloses no cell's centre": 'Хэмжээгүй: хэсэг загварын нэг нүднээс нимгэн тул ямар ч нүдний төвийг агуулаагүй',
        "All {0} ensemble inversions agree on {1} of the whole shell's volume": 'Ансамблийн бүх {0} урвуу бодлого бүхэл бүрхүүлийн эзлэхүүний {1}-д санал нийлнэ',
        'Whole shell': 'Бүхэл бүрхүүл', 'Pieces drawn': 'Зурсан тусдаа хэсгийн тоо',
        'Porphyry Cu-Mo(-Au) stockwork': 'Порфирын Cu-Mo(-Au) штокверк', 'Porphyry Mo(-W-Cu) stockwork, low fluorine': 'Порфирын Mo(-W-Cu) штокверк, фтор багатай',
        'Buried mineralised intrusion (cupola)': 'Далд хүдэржсэн интрузив (купол)', 'Cu(-Au-Mo) skarn': 'Cu(-Au-Mo) скарн', 'Fe-Zn(-Pb) skarn': 'Fe-Zn(-Pb) скарн',
        'Polymetallic Ag-Pb-Zn(-Cu) vein or replacement': 'Олон металлын Ag-Pb-Zn(-Cu) судал эсвэл орлуулалт',
        'Epithermal Ag-Au vein (low or intermediate sulphidation)': 'Эпитермал Ag-Au судал (бага эсвэл дунд сульфиджилттай)',
        'Greisen Sn-W': 'Грейзен Sn-W', 'Intrusion-related gold (reduced)': 'Интрузитэй холбоотой алт (ангижирсан)',
        'Cu-Zn volcanogenic massive sulphide': 'Cu-Zn галт уулын гаралтай массив сульфид',
        'Pyritic silicified replacement (distal or epithermal)': 'Пириттэй цахиуржсан орлуулалт (алслагдсан эсвэл эпитермал)',
        'Barren rock unit': 'Хүдэржилтгүй чулуулгийн нэгж',
        'Bayes factor against the other models (log10)': 'Бусад загваруудтай харьцуулсан Байесийн фактор (log10)',
        'Bayes factor against barren ground (log10)': 'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор (log10)',
        'relative weight': 'харьцангуй жин', 'Deposit model ranked first': 'Нэгдүгээр эрэмбэтэй ордын загвар',
        'Families of evidence observing each cell': 'Нүд бүрийг ажигласан нотолгооны бүлгүүд',
        'no family observes the cell': 'нүдийг нэг ч нотолгооны бүлэг ажиглаагүй', 'no family': 'бүлэг алга', '1 family': '1 бүлэг',
        "log10 of the Bayes factor of each cell's evidence under the model against the licence's other models together, each weighted by its prior: 0 favours neither, 2 is a factor of 100, where Jeffreys calls evidence decisive; larger factors saturate. Drawn between the cell centres; the cells are the values.":
            'Нүд бүрийн нотолгооны энэ загвар ба тусгай зөвшөөрлийн бусад загваруудыг (тус бүрийг априори магадлалаар нь жинлэн) нийтэд нь харьцуулсан Байесийн факторын log10: 0 нь аль алиныг дэмжихгүй, 2 нь 100 дахин буюу Жеффрисийн шийдвэрлэх нотолгоо гэж нэрлэсэн хэмжээ; түүнээс их фактор ижил өнгөөр ханана. Нүдний төвүүдийн хооронд зурсан; утгууд нь нүднүүдийнх.',
        "log10 of the Bayes factor of each cell's evidence under the model against barren ground: 0 favours neither, 2 is a factor of 100, where Jeffreys calls evidence decisive; larger factors saturate. Drawn between the cell centres; the cells are the values.":
            'Нүд бүрийн нотолгооны энэ загвар ба хүдэржилтгүй чулуулгийг харьцуулсан Байесийн факторын log10: 0 нь аль алиныг дэмжихгүй, 2 нь 100 дахин буюу Жеффрисийн шийдвэрлэх нотолгоо гэж нэрлэсэн хэмжээ; түүнээс их фактор ижил өнгөөр ханана. Нүдний төвүүдийн хооронд зурсан; утгууд нь нүднүүдийнх.',
        "The model's relative weight under the catalogue's drafted likelihoods and the licence's priors; not the probability that a deposit exists. Drawn between the cell centres; the cells are the values.":
            'Каталогийн төсөл үнэний хувь бүхий функцууд ба тусгай зөвшөөрлийн априори магадлалын дор загварын харьцангуй жин; орд байх магадлал биш. Нүдний төвүүдийн хооронд зурсан; утгууд нь нүднүүдийнх.',
        'The model with the greatest relative weight, its weight interpolated between the cell centres; the cells are the values.':
            'Хамгийн их харьцангуй жинтэй загвар; жинг нүдний төвүүдийн хооронд интерполяцласан; утгууд нь нүднүүдийнх.',
        "How many families of evidence observe each cell's window, the count interpolated between the cell centres; the cells are the values.":
            'Нүд бүрийн цонхыг хэдэн нотолгооны бүлэг ажигласан; тоог нүдний төвүүдийн хооронд интерполяцласан; утгууд нь нүднүүдийнх.',
        "Deposit maps and their outlines are drawn between the cell centres, as their package draws them (the owner's decision of 2 December 2026): each map's colours are blended linearly between its cells' centres, the model ranked first and the families observing are drawn as the areas the package contours there, and the outlines (each model's Bayes factor against barren ground and relative weight at the processing standard's levels, each named in its legend, and the edges of the ground each model ranks first) are contoured between the centres, never into a cell nothing observes; a display only. The cells, in the package's rasters, are the values.":
            'Ордын зургууд ба тэдгээрийн хүрээг багцынхаа зурдгаар нүдний төвүүдийн хооронд зурна (эзэмшигчийн 2026 оны 12-р сарын 2-ны шийдвэр): зураг бүрийн өнгийг нүднүүдийн төвүүдийн хооронд шугаман холиж, нэгдүгээр эрэмбэтэй загвар ба ажигласан бүлгүүдийг багцын тэнд контурласан талбайгаар зурж, хүрээг (загвар бүрийн хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор ба харьцангуй жинг боловсруулалтын стандартын түвшнүүдэд, тус бүрийг тэмдэглэгээнд нь нэрлэж, мөн загвар бүрийн нэгдүгээр эрэмбэлэгдсэн газрын захыг) төвүүдийн хооронд, ямар ч бүлэг ажиглаагүй нүд рүү орохгүйгээр контурлана; зөвхөн дүрслэл. Утгууд нь багцын растерт буй нүднүүдийнх.',
        'Deposit maps lie on the ground as their package draws them, each cell scored as the centre of a window treated as a detail area is: a deposit model\'s log10 Bayes factor against the other models together and against barren ground, from -2 to 2 on one diverging scale, each model\'s relative weight from 0 to 1, the model ranked first and how many families of evidence observe each cell. A map is not the probability that a deposit exists.':
            'Ордын зургууд газрын гадарга дээр багцынхаа зурдгаар хэвтэнэ; нүд бүрийг нарийвчилсан талбайн адил үнэлсэн цонхны төв гэж тооцсон: ордын загварын бусад загваруудтай нийтэд нь болон хүдэржилтгүй чулуулагтай харьцуулсан Байесийн факторын log10 (нэг хоёр талт шкалаар -2-оос 2 хүртэл), загвар бүрийн харьцангуй жин (0-ээс 1 хүртэл), нэгдүгээр эрэмбэтэй загвар, нүд бүрийг хэдэн нотолгооны бүлэг ажигласан. Зураг нь орд байх магадлал биш.',
        // How the page draws, which changes no value (displayNotes)
        'Outline the bodies': 'Биетүүдийн хүрээг зурах',
        // The look switches under Display (scene_look.ts) and focus on a body.
        'Soft light': 'Зөөлөн гэрэл', 'Shade the hollows': 'Хонхорыг сүүдэрлэх',
        'Firmer rims on see-through shells': 'Тунгалаг бүрхүүлийн захыг тодруулах',
        'Nearer see-through shell in front': 'Ойрх тунгалаг бүрхүүлийг урд харуулах',
        'Haze and sky': 'Манан ба тэнгэр', 'Light the ground from several sides': 'Газрын гадаргыг олон талаас гэрэлтүүлэх',
        'Dash hidden lines': 'Далд шугамыг тасархайгаар зурах', 'Lit tubes for holes close up': 'Ойроос цооногийг гэрэлтсэн хоолойгоор зурах',
        'Bodies from cells': 'Нүднээс тогтсон биетүүд', 'Contoured between cell centres': 'Нүдний төвүүдийн хооронд изолиноор',
        "Blocky, on the cells' faces": 'Шоо хэлбэрээр, нүдний талсаар', "Smooth-lit, on the cells' faces": 'Нүдний талсаар, зөөлөн гэрэлтүүлэгтэй',
        'Fully smoothed (display only)': 'Бүрэн зөөлрүүлсэн (зөвхөн харуулахад)',
        'Focus': 'Төвлөрөх', 'Leave focus': 'Төвлөрлөөс гарах',
        "Presentation only: the look switches under Display change how the view is drawn, never a value, a colour scale or a body's extent. Soft light gives part of the key light to the sky and the ground, so a face lit head-on keeps its legend's colour and a face turned away keeps more of its light; Shade the hollows darkens the solids where they fold in; Firmer rims makes a see-through shell more opaque where it turns away from the eye; Nearer see-through shell in front weights each see-through shell and geological surface by how near it lies, by no more than two sorted layers differ, and leaves the see-through ground and the sections unweighted; Haze and sky fades only what lies well beyond the point the camera turns about toward the horizon's colour and lightens the backdrop at the horizon; the ground's relief is lit from four directions; hidden stretches of lines are drawn dashed; a hole is drawn as a lit tube where it is wider on the screen than its line. Bodies from cells draws a deposit body contoured between its cells' centres (as the page opens), blocky on the cells' faces, on the faces with smoothed light, or fully smoothed, never more than half a cell from the faces; its details always read its cells. Every line keeps one width on the screen: the licence boundary a thin black line and the areas' outlines a thin dashed black one, neither cased, then, each narrower than the one before and with a dark casing, the survey lines, the tracks and routes and the contours; a snapshot draws a line as many times wider as its picture is larger. Focus, in a body's details, glides to the body, fades the rest, and opens the ground above it; Esc leaves.":
            "Зөвхөн харуулахад: Харагдац доорх дүр төрхийн сонголтууд зөвхөн зурах аргыг өөрчилнө, ямар ч утга, өнгөний шатлал, биетийн хэмжээг өөрчлөхгүй. Зөөлөн гэрэл үндсэн гэрлийн хэсгийг тэнгэр, газарт шилжүүлдэг тул шууд гэрэлтсэн тал домгийнхоо өнгийг хадгалж, эсрэг харсан тал илүү гэрэлтэй үлдэнэ; Хонхорыг сүүдэрлэх нь биетийн хотойсон хэсгийг бараан болгоно; Тунгалаг бүрхүүлийн захыг тодруулах нь нүднээс эргэсэн хэсгийг илүү тод болгоно; Ойрх тунгалаг бүрхүүлийг урд харуулах нь тунгалаг бүрхүүл, геологийн гадаргуу бүрийг ойрын зайгаар нь, эрэмбэлсэн хоёр давхаргын хэрээр жинлэх ба тунгалаг газрын гадарга, зүсэлтүүдийг адил тэнцүү үлдээнэ; Манан ба тэнгэр нь камерын эргэх цэгээс хол орших зүйлсийг л тэнгэрийн хаяаны өнгө рүү бүдгэрүүлж, тэнгэрийн хаяаг цайвар болгоно; газрын гадаргыг дөрвөн чиглэлээс гэрэлтүүлнэ; шугамын далд хэсгийг тасархайгаар зурна; цооног дэлгэц дээр шугамаасаа өргөн болсон газарт гэрэлтсэн хоолойгоор зурагдана. Нүднээс тогтсон биетүүд нь ордын биетийг нүдний төвүүдийн хооронд изолиноор (хуудас нээгдэхэд), нүдний талсаар шоо хэлбэрээр, талсаар нь зөөлөн гэрэлтүүлэгтэй эсвэл бүрэн зөөлрүүлж зурна, талсаас хагас нүднээс илүү холдохгүй; дэлгэрэнгүй нь үргэлж нүднүүдээс уншина. Шугам бүр дэлгэц дээр нэг өргөнтэй: тусгай зөвшөөрлийн хил нарийн хар шугам, талбайн хүрээ нарийн хар тасархай шугам, аль аль нь хүрээгүй; дараа нь тус бүр өмнөхөөсөө нарийн, бараан хүрээтэй хэмжилтийн шугам, зам, изолин; зураг авахад зургийн томрох хэрээр шугам өргөсөнө. Биетийн дэлгэрэнгүй дэх Төвлөрөх нь биет рүү гулсан очиж, бусдыг бүдгэрүүлж, дээрх газрыг нээнэ; Esc дарж гарна.",
        'Isolate': 'Тусгаарлах', 'Show all': 'Бүгдийг харуулах', 'Isolated: {0}': 'Тусгаарласан: {0}',
        'Overview map': 'Тойм зураг',
        'Click a place to look at it': 'Газар дээр дарж тийш харах',
        'Presentation only: the overview map, a panel the bar along the left edge opens, shows the licence, its areas and IP lines in plan, north up, at one scale east and north, with the camera, the ground it sees and the point it looks at; a click on it moves that point there.':
            'Зөвхөн дүрслэл: зүүн захын товчлууруудын баганаас нээгддэг тойм зураг нь тусгай зөвшөөрөл, түүний талбай ба ӨТ шугамуудыг хойд зүг дээш, зүүн ба хойд чиглэлд нэг масштабтайгаар, камер, түүний харж буй газар болон харах цэгийн хамт харуулна; зураг дээр дарахад харах цэгийг тэнд шилжүүлнэ.',
        'The other shells and surfaces are drawn as faint ghosts and cannot be picked.': 'Бусад бүрхүүл, гадаргууг бүдэг сүүдэр мэт зурсан бөгөөд сонгох боломжгүй.',
        "Presentation only: Isolate, in a shell's or a geological surface's details or by right-clicking or long-pressing a shell, draws every other shell and surface as a faint ghost, each surface at 12 % opacity (a closed shell seen through both its sides about 23 %), which cannot be picked; drapes, sections, holes and labels stay as they are. Show all or Esc ends it.":
            'Зөвхөн дүрслэл: бүрхүүл эсвэл геологийн гадаргуугийн дэлгэрэнгүйд, эсвэл бүрхүүл дээр баруун товч дарах буюу удаан дарж «Тусгаарлах»-ыг сонговол бусад бүх бүрхүүл, гадаргууг бүдэг сүүдэр мэт зурна: гадаргуу бүр 12 %-ийн тод байдалтай (битүү бүрхүүлийн хоёр талыг нэвт харахад ойролцоогоор 23 %), тэдгээрийг сонгох боломжгүй; газарт буулгасан зураг, огтлол, цооног, шошго хэвээр үлдэнэ. «Бүгдийг харуулах» эсвэл Esc үүнийг дуусгана.',
        "Presentation only: with Outline the bodies on, each body's silhouette and its edges sharper than {0}° are drawn as thin dark lines. They are off when the page opens, since on the many small shells of a licence-wide view they darken the shells' colours.":
            '«Биетүүдийн хүрээг зурах» асаалттай үед биет бүрийн дүрсийн хүрээ болон {0}°-аас хурц ирмэгийг нимгэн бараан шугамаар зурна (зөвхөн дүрслэл). Тусгай зөвшөөрлийн хэмжээний харагдацад олон жижиг бүрхүүлийн өнгийг бараантуулдаг тул хуудас нээгдэхэд унтраалттай байна.',
        "Presentation only: bodies, shells and geological surfaces are lit by a key light from the viewer's upper right, a lighter sky above and a darker ground below, added in linear colour with a soft roll-off toward white; a face lit head-on shows its legend colour, within 1.4 CIEDE2000. Draped images, sections, samples and holes are drawn unlit in their legends' colours.":
            'Зөвхөн дүрслэл: биет, бүрхүүл, геологийн гадаргууг харагчийн баруун дээд талаас тусах гол гэрэл, дээрээс цайвар тэнгэр, доороос бараан газрын гэрлээр шугаман өнгөөр нэмж гэрэлтүүлэн, тод хэсгийг цагаан руу зөөлөн шилжүүлдэг; гэрэлд шууд харсан гадаргуу тэмдэглэгээний өнгөө CIEDE2000-аар 1.4-өөс ихгүй зөрүүтэй харуулна. Газарт буулгасан зураг, огтлол, дээж, цооногийг гэрэлтүүлэлгүйгээр тэмдэглэгээний өнгөөр нь зурна.',
        "Presentation only: the corners of the shells, sections and sample markers are stored in steps of at most 5 cm within each one's box, so none is drawn more than 2.5 cm from where it was computed; the models' cells and the runs' records stay the data.":
            'Зөвхөн дүрслэл: бүрхүүл, огтлол, дээжийн тэмдэгтийн оройн цэгүүдийг тус бүрийн хүрээн дотор 5 см-ээс ихгүй алхмаар хадгалдаг тул аль нь ч тооцоолсон байрлалаасаа 2.5 см-ээс илүү зөрж зурагдахгүй; загварын нүднүүд болон ажлын бүртгэлүүд өгөгдөл хэвээр байна.',
        // Labels, the ground and the shells' pieces as the scene draws them.
        "Porphyry Cu-Mo": "Порфирын Cu-Mo",
        "Porphyry Mo": "Порфирын Mo",
        "Buried intrusion": "Далд интрузив",
        "Cu skarn": "Cu скарн",
        "Fe-Zn skarn": "Fe-Zn скарн",
        "Polymetallic vein": "Олон металлын судал",
        "Epithermal Ag-Au": "Эпитермал Ag-Au",
        "Intrusion-related Au": "Интрузитэй холбоотой Au",
        "Cu-Zn VMS": "Cu-Zn массив сульфид",
        "Pyritic replacement": "Пириттэй орлуулалт",
        "Barren rock": "Хүдэржилтгүй чулуулаг",
        "Hide pieces smaller than {0} model cells": "Загварын {0} нүднээс жижиг хэсгийг нуух",
        "Presentation only: the labels give way to one another so that none covers another: the areas' names first, then the deposit bodies', the lines' and every other feature's, the coordinates last, each moved beside what it names where its own place is taken, and left out where there is no room until the camera gives it some. Every deposit body's name is always written: where no clear place is left it is written over the labels there, but not under a panel, where it could not be read. The name of a body whose run ranks barren ground first takes its place after the others'. A line's or a feature's name shows once it is drawn wide enough on the screen to carry it. A deposit body's label gives its rank, its leading deposit model's short name, that model's weight as a percentage and its band of evidence, and, where its run ranks barren ground first, barren ground first with barren ground's weight after them; the full name is on the label's hover and in the body's details.": "Зөвхөн дүрслэл: шошгууд бие биенээ дарахгүйн тулд ээлжилнэ: эхлээд талбайн нэр, дараа нь ордын таамаглалын биетийн, шугамын болон бусад объектын нэр, хамгийн сүүлд координат; өөрийн байр нь эзлэгдсэн бол нэрлэж буй зүйлийнхээ хажууд шилжиж, зай байхгүй бол камер зай гаргах хүртэл харагдахгүй. Ордын таамаглалын биет бүрийн нэр үргэлж бичигдэнэ: чөлөөтэй байр үлдээгүй бол тэнд байгаа шошгын дээгүүр бичигдэнэ, харин самбарын доор уншигдахгүй тул бичигдэхгүй. Ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн биетийн нэр бусдынхаас хойно байраа эзэлнэ. Шугам эсвэл объектын нэр нь тухайн зүйл дэлгэц дээр нэрээ багтаахуйц өргөн зурагдсан үед гарна. Ордын таамаглалын биетийн шошго нь түүний эрэмбэ, тэргүүлэх ордын загварын товч нэр, тэр загварын жингийн хувь, нотолгооны зэрэглэлийг, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн бол «хүдэржилтгүй чулуулаг нэгдүгээрт» гэдгийг хүдэржилтгүй чулуулгийн жингийн хамт ард нь заана; бүтэн нэр шошгон дээр заагчийг барихад болон биетийн дэлгэрэнгүйд харагдана.",
        "Presentation only: the ground is the terrain over its whole extent: where the ground image has no pixel, beyond its extent or where it is clear, and all over when the image list says None, the terrain is drawn in grey, lit from the north-west as a hillshade is, and the image lies over it in its own colours. The ground opacity fades the whole ground, the image and the grey relief alike: at 100 % the ground is opaque where nothing else is drawn on the same line of sight, lower down it is drawn see-through at that opacity, and at 0 it is not drawn at all, so whatever lies beneath it shows whole. Over the shells, sections, surfaces and holes beneath or above it the ground is drawn at {0} % of the ground opacity, so they show through it even at 100 %.":
            "Зөвхөн дүрслэл: газар нь бүх хүрээгээрээ газрын гадарга юм: газрын зургийн пиксел байхгүй газарт, түүний хүрээнээс гадна эсвэл тунгалаг хэсэгт, мөн зургийн жагсаалтад «Байхгүй» сонгосон үед газар бүхэлдээ, газрын гадаргыг баруун хойд зүгээс гэрэлтүүлсэн рельефийн сүүдэр мэт саарал өнгөөр зурж, зургийг түүн дээр өөрийн өнгөөр нь тавина. Газрын тод байдал нь газрыг бүхэлд нь, зураг болон саарал рельефийг адилхан бүдгэрүүлнэ: 100 %-д харах шугам дээр өөр юу ч зурагдаагүй газарт газар тунгалаг бус, бууруулах тусам тэр тод байдлаараа нэвт харагдахаар зурагдаж, 0-д огт зурагдахгүй тул доор нь байгаа бүхэн бүтнээрээ харагдана. Газрын доор эсвэл дээр байгаа бүрхүүл, огтлол, гадарга, цооног дээр газрыг газрын тод байдлын {0} %-иар зурдаг тул тэдгээр нь 100 %-д ч нэвт харагдана.",
        "Presentation only: far off, the sample markers grow about their ground points until the smallest is {0} pixels across, those above a population's fence growing as much and staying the larger, so that a licence-wide view shows every sample; close up each is drawn at its own size.":
            "Зөвхөн дүрслэл: алсаас харахад дээжийн тэмдэгтүүд газар дээрх цэгээ тойрон томорч, хамгийн жижиг нь {0} пиксел өргөн болно; түүврийн аномалийн босгоос дээш тэмдэгтүүд мөн адил томорч томоороо үлдэнэ, ингэснээр тусгай зөвшөөрлийн хэмжээний харагдацад дээж бүр харагдана; ойроос харахад тэмдэгт бүрийг өөрийн хэмжээгээр зурна.",
        "Presentation only: far off, a section's picture is drawn from levels each the average of the one above (a class picture's by its commonest class), as the ground images are, so that a licence-wide view does not show one cell in many for each pixel of the screen; close up every cell is drawn whole.":
            "Зөвхөн дүрслэл: алсаас харахад огтлолын зургийг газрын зургийн адил, түвшин бүр нь дээд түвшнийхээ дундаж (ангиллын зурагт хамгийн олон давтагдсан анги) байх түвшнүүдээс зурдаг тул тусгай зөвшөөрлийн хэмжээний харагдацад дэлгэцийн пиксел бүрт олон нүдний зөвхөн нэг нь харагдахгүй; ойроос харахад нүд бүрийг бүтнээр нь зурна.",
        "Presentation only: with Hide pieces smaller than {0} model cells on, every separate piece of a shell whose volume is less than {0} of its model's display cells (an open piece, cut by the ground or the model's edge, measured by its bounding box) is left out of the view, so a licence-wide view shows the bodies rather than flecks of single cells. The shell's details, volumes and records keep every piece. It is on when the page opens.":
            "Зөвхөн дүрслэл: «Загварын {0} нүднээс жижиг хэсгийг нуух» асаалттай үед бүрхүүлийн эзлэхүүн нь (газар эсвэл загварын захаар зүсэгдсэн нээлттэй хэсгийнх бол хүрээлэх хайрцгийнх нь эзлэхүүн) загварын харуулах {0} нүднээс бага тусдаа хэсэг бүрийг харагдацаас хасдаг тул тусгай зөвшөөрлийн хэмжээний харагдацад ганц нүдний жижиг толбо биш биетүүд харагдана. Бүрхүүлийн дэлгэрэнгүй, эзлэхүүн, бүртгэлд бүх хэсэг хадгалагдана. Хуудас нээгдэхэд асаалттай байна.",
        'How certain the body is': 'Биет хэр тодорхой вэ',
        'certain core, every member': 'тодорхой цөм, бүх гишүүн', 'widest extent, any member': 'хамгийн өргөн хүрээ, аль нэг гишүүн',
        'Ensemble members': 'Ансамблийн гишүүд', 'Held by every member': 'Бүх гишүүнд байгаа', 'Certainty': 'Тодорхой байдал',
        'All {0} ensemble inversions agree on {1} of its volume': 'Ансамблийн бүх {0} урвуу бодлого эзлэхүүнийх нь {1}-д санал нийлнэ', "{0} of the body's volume": 'биетийн эзлэхүүний {0}',
        'Members agreeing, on average': 'Санал нийлсэн гишүүд, дунджаар', 'Body volume': 'Биетийн эзлэхүүн',
        'Certain core volume': 'Тодорхой цөмийн эзлэхүүн', 'Widest extent volume': 'Хамгийн өргөн хүрээний эзлэхүүн', 'Counted on': 'Тоолсон нүднүүд',
        'Drawn': 'Зурсан', 'Drawn within': 'Зурсан хүрээ',
        '{0} of {1}': '{1}-ээс {0}', '{0}: no shell at this level': '{0}: энэ түвшинд бүрхүүлгүй', 'Below the depth of investigation': 'Судалгааны гүнээс доош',
        'Zoom to the layer': 'Давхарга руу ойртуулах', 'Show details': 'Дэлгэрэнгүйг харуулах', 'Opacity': 'Тод байдал',
        'Filter layers': 'Давхарга шүүх', 'No layer matches': 'Тохирох давхарга алга', 'Try another name, in English or in Mongolian.': 'Өөр нэрээр, англи эсвэл монголоор хайна уу.',
        'Very strong evidence': 'Нотолгоо маш хүчтэй', 'Strong evidence': 'Нотолгоо хүчтэй', 'Positive evidence': 'Нотолгоо эерэг', 'Weak evidence': 'Нотолгоо сул',
        "A licence-wide model: drawn wherever it was inverted except in the ground the view's area models cover, which show that ground at their own detail, so the two are never drawn over each other (the owner's decision of 4 December 2026).": "Тусгай зөвшөөрлийн хэмжээний загвар: урвуу бодлого хийсэн бүх газарт зурагдах боловч харагдацын талбайн загваруудын хамарсан газарт зурагдахгүй, тэр газрыг талбайн загварууд өөрсдийн нарийвчлалаар харуулдаг тул хоёулаа хэзээ ч бие биенийхээ дээр зурагдахгүй (эзэмшигчийн 2026 оны 12-р сарын 4-ний шийдвэр).",
        'The ground every member of the ensemble puts at or above the level': 'Ансамблийн бүх гишүүн түвшинд буюу түүнээс дээш гэж үзсэн газар',
        'The ground any member of the ensemble puts at or above the level': 'Ансамблийн аль нэг гишүүн түвшинд буюу түүнээс дээш гэж үзсэн газар',
        "The shell": "Биет өөрөө", "Its certain core: every member draws it": "Тодорхой цөм: ансамблийн бүх гишүүн үүнийг зурна",
        "Its widest extent: any member draws it": "Хамгийн өргөн хүрээ: аль нэг гишүүн үүнийг зурна",
        "Drawn solid in its shell's colour in place of each shell switched on whose model holds its ensemble.": "Загвар нь ансамблиа хадгалсан, асаасан биет бүрийн оронд түүний өнгөөр цул зурна.",
        'Magnetic and chargeable coincidence': 'Соронзон ба цэнэглэгдэх биетийн давхцал',
        'magnetic and chargeable coincidence': 'соронзон ба цэнэглэгдэх биетийн давхцал', 'Coincidence {0}': 'Давхцал {0}',
        'Drawn solid: lower Shell opacity, under Display, to see them inside the shells.': 'Цул зурсан: биетүүдийн дотор харахын тулд Харагдац хэсгийн Биетийн тод байдлыг багасгана уу.',
        'Share of the magnetic body': 'Соронзон биетээс эзлэх хувь', 'Share of the chargeable body': 'Цэнэглэгдэх биетээс эзлэх хувь',
        'Share inside both depths of investigation': 'Хоёр загварын судалгааны гүнд орох хувь', 'Pieces': 'Хэсгийн тоо', 'Cells': 'Нүд',
        '{0} cells of {1} m': '{1} m-ийн {0} нүд', 'Body': 'Биет', 'Inversion': 'Урвуу бодлого', 'Level': 'Түвшин', 'Level basis': 'Түвшний үндэслэл',
        'Magnetic body': 'Соронзон биет', 'Chargeable body': 'Цэнэглэгдэх биет',
        'the 90th percentile of the interpretable model, or its floor where higher (set by the percentile)':
            'тайлбарлах боломжтой загварын 90-р перцентиль, эсвэл түүнээс өндөр бол доод хязгаар (перцентилээр тогтоосон)',
        'the 90th percentile of the interpretable model, or its floor where higher (set by the floor)':
            'тайлбарлах боломжтой загварын 90-р перцентиль, эсвэл түүнээс өндөр бол доод хязгаар (доод хязгаараар тогтоосон)',
        'the chargeable threshold the run recorded for the fit': 'ажиллагааны тухайн тохиролд бүртгэсэн цэнэглэгдэлтийн босго',
        'Magnetic and chargeable coincidence volumes (sky blue) are the 25 m cells of the body inventory\'s lattice that a magnetic body and a chargeable body both hold. A magnetic body is the body inventory\'s: the susceptibility model inside its judged depth of investigation, its sensitivity above the model\'s 25th percentile, cut at the 90th percentile of that ground or at the model\'s floor (the lowest fixed level its run was given, 0.01 SI) where that is higher, the level the drill calculation reads. A chargeable body is the joint 3-D IP model\'s chargeability at or above the chargeable threshold its run recorded, inside the same kind of ground. Pieces of fewer than 8 cells are left out. Each is contoured as a shell at a fixed level is: on its cells, on a grid twice as fine interpolated linearly between their centres, where the first of the two models falls below its level, neither the model nor the surface smoothed. They open shown and are drawn solid whatever the shell opacity, so lowering Shell opacity, under Display, shows them inside the shells.':
            'Соронзон ба цэнэглэгдэх биетийн давхцлын эзлэхүүнүүд (цэнхэр) нь биетийн бүртгэлийн торын 25 m нүднүүдээс соронзон биет ба цэнэглэгдэх биет хоёулаа эзэлсэн нүднүүд юм. Соронзон биет нь биетийн бүртгэлийнх: соронзон мэдрэмжийн загварыг үнэлсэн судалгааны гүн дотор, мэдрэмж нь загварын 25-р перцентилээс дээш газарт авч, тэр газрын 90-р перцентилээр, эсвэл загварын доод хязгаар (ажиллагаанд өгсөн хамгийн бага тогтмол түвшин, 0.01 SI) түүнээс өндөр бол түүгээр огтолсон бөгөөд өрөмдлөгийн тооцоо энэ түвшинг уншдаг. Цэнэглэгдэх биет нь хамтарсан 3D ӨТ загварын цэнэглэгдэх чадвар ажиллагааны бүртгэсэн цэнэглэгдэлтийн босгоос дээш байгаа ижил төрлийн газар юм. 8-аас цөөн нүдтэй хэсгийг орхисон. Тус бүрийг тогтмол түвшний биетийн адилаар контурласан: нүднүүд дээр нь, нүдний төвүүдийн хооронд шугаман интерполяцласан хоёр дахин нарийн торонд, хоёр загварын аль нэг нь түвшнээсээ доош орох газраар, загвар ч гадарга ч тэгшитгээгүй. Тэдгээр нь харагдах байдлаар нээгдэх ба биетийн тод байдлаас үл хамааран цул зурагдана; Харагдац хэсгийн Биетийн тод байдлыг багасгавал биетүүдийн дотор харагдана.',
        "How certain each body is (under Geophysics): for a shell whose model holds its sensitivity ensemble, nine deterministic inversions with the readings' errors and the regularisation length scaled (not a posterior), the certain core is the ground every member puts at or above the shell's level and the widest extent the ground any member does, each contoured from the members' least and greatest value in each cell exactly as the shell's own solid is: the same cells and depth of investigation, a fixed level on the model as inverted and not smoothed, a percentile level on the model smoothed by one cell with the shell's surface pass. The reader chooses what every such shell is drawn as: the shell, its certain core or its widest extent, one at a time, each solid in the shell's colour; the page opens on the shell. Each shell's details give the share of its volume every member holds and the mean share of members agreeing, counted on the model's cells.": "Биет бүр хэр тодорхой вэ (Геофизик хэсэгт): загвар нь мэдрэмжийн ансамблиа хадгалсан биетийн хувьд — уншилтын алдаа ба регуляризацийн уртыг өөрчилсөн есөн детерминистик урвуу бодлого (апостериор биш) — тодорхой цөм нь бүх гишүүн биетийн түвшинд буюу түүнээс дээш гэж үзсэн газар, хамгийн өргөн хүрээ нь аль нэг гишүүн тэгж үзсэн газар бөгөөд тус бүрийг нүд бүр дэх гишүүдийн хамгийн бага ба хамгийн их утгаас биетийн өөрийн цулыг яг адилаар контурласан: ижил нүд ба судалгааны гүн, тогтмол түвшинг урвуу бодлогын загвар дээр тэгшитгэлгүй, перцентилийн түвшинг нэг нүдээр тэгшитгэсэн загвар дээр биетийн гадаргын шүүлтүүртэй. Ийм биет бүрийг юу болгож зурахыг уншигч сонгоно: биет өөрөө, түүний тодорхой цөм эсвэл хамгийн өргөн хүрээ, нэг удаад нэгийг, тус бүрийг биетийн өнгөөр цул; хуудас биетээр нээгдэнэ. Биет бүрийн дэлгэрэнгүйд эзлэхүүнийх нь бүх гишүүнд байгаа хувь болон санал нийлсэн гишүүдийн дундаж хувийг загварын нүдээр тоолж өгнө.",
        'No magnetic model of the view covers the ground of a joint 3-D IP model, so no coincidence is drawn.':
            'Харагдацын аль ч соронзон загвар хамтарсан 3D ӨТ загварын газрыг хамардаггүй тул давхцал зураагүй.',
        'Part {0}': 'Хэсэг {0}', 'Model body': 'Загварын биет', 'Below detection': 'Илрүүлэх хязгаараас доош', 'Class': 'Ангилал',
        'More values': 'Бусад утга', 'Location': 'Байрлал', 'Geological surface': 'Геологийн гадарга',
        'Not displayed — collar or trajectory coordinates incomplete': 'Харуулаагүй — амсар эсвэл замналын координат дутуу',
        'source intervals, spatial position unavailable': 'эх интервалууд, орон зайн байрлал алга',
        'From m': 'Эхлэл м', 'To m': 'Төгсгөл м', 'Source value': 'Эх утга', 'Source value ({0})': 'Эх утга ({0})', 'Qualifier': 'Тодотгол',
        'Method': 'Арга', 'Source SHA256': 'Эх файлын SHA256', 'Source locator': 'Эх байршил', 'Show source notes': 'Эх тэмдэглэлийг харуулах',
        'Depth along hole': 'Цооногийн дагуух гүн', 'Overlapping results': 'Давхацсан үр дүн', 'Qualified result': 'Тодотголтой үр дүн',
        'No recorded value': 'Бүртгэгдсэн утга алга', 'Spatial support': 'Орон зайн дэмжлэг', 'Unlocated — no display geometry': 'Байршилгүй — харуулах геометр алга',
        'Core photograph': 'Кернийн зураг', 'Source intervals': 'Эх интервалууд', 'Result': 'Үр дүн', 'Support': 'Дэмжлэг',
        'Point observation; no interval grade or true width': 'Цэгийн ажиглалт; интервалын агуулга эсвэл жинхэнэ зузаан биш',
        'Units': 'Нэгж', 'Unknown — no conversion applied': 'Тодорхойгүй — хөрвүүлээгүй', 'Instrument': 'Багаж', 'Unrecorded': 'Бүртгэгдээгүй',
        'Observations': 'Ажиглалт', 'Unit authority': 'Нэгжийн эх сурвалж', 'point observations': 'цэгийн ажиглалтууд',
        'Original point observations — repeats kept separately': 'Анхны цэгийн ажиглалтууд — давталтыг тусад нь хадгалсан',
        'Sample / reading': 'Дээж / уншилт', 'Source result': 'Эх үр дүн', 'Raw value': 'Анхны утга',
        'Provider error (not full analytical uncertainty)': 'Нийлүүлэгчийн алдаа (шинжилгээний бүрэн тодорхойгүй байдал биш)',
        'Error units': 'Алдааны нэгж', 'LOD / screening bound (see source notes)': 'Илрүүлэх хязгаар / шүүлтийн хязгаар (эх тэмдэглэлийг үзнэ үү)',
        'LOD / bound units': 'Илрүүлэх хязгаар / хязгаарын нэгж', 'Source unit statement': 'Эх нэгжийн тодорхойлолт', 'Depth authority': 'Гүний эх сурвалж',
        '(units unknown)': '(нэгж тодорхойгүй)', 'constant recorded value': 'тогтмол бүртгэгдсэн утга',
        'Overlapping results — click for records': 'Давхацсан үр дүн — бичлэгийг харахын тулд дарна уу',
        'Qualified result — click for qualifier': 'Тодотголтой үр дүн — тодотголыг харахын тулд дарна уу',
        '{0} unlocated source intervals': 'Байршилгүй {0} эх интервал',
        'Point observations only; marker size is a display symbol, not sample length.': 'Зөвхөн цэгийн ажиглалт; тэмдгийн хэмжээ нь дээжийн урт биш, зөвхөн тэмдэг.',
        'Native {0} scale.': 'Анхны {0} шкал.', 'Units unknown; no conversion applied.': 'Нэгж тодорхойгүй; хөрвүүлээгүй.',
        'Repeated point observations — click for every original record': 'Давтагдсан цэгийн ажиглалт — анхны бичлэг бүрийг харахын тулд дарна уу',
        'Censored / qualified point — click for raw value': 'Хязгаарлагдсан / тодотголтой цэг — анхны утгыг харахын тулд дарна уу',
        '{0} unlocated source observations': 'Байршилгүй {0} эх ажиглалт',
        // Logged values and channels the pipeline writes
        'present': 'илэрсэн', 'not logged': 'бүртгээгүй', 'not classed': 'ангилаагүй', 'unrecorded': 'бүртгэгдээгүй',
        'explained by the log': 'бүртгэлээр тайлбарлагдсан', 'not explained by the log': 'бүртгэлээр тайлбарлагдаагүй',
        'Historical log: class read from the description': 'Түүхэн бүртгэл: тодорхойлолтоос уншсан ангилал',
        'Historical log: rock unit read from the description': 'Түүхэн бүртгэл: тодорхойлолтоос уншсан чулуулгийн нэгж',
        'Never recorded': 'Бүртгэгдээгүй',
        'Logged lithology (2026 log)': 'Бүртгэсэн чулуулаг (2026 оны бүртгэл)',
        'Rock class read from core pXRF chemistry (not a log)': 'Кернийн pXRF химиэс уншсан чулуулгийн ангилал (бүртгэл биш)',
        'projected onto plan': 'төлөвлөгөөнд проекцолсон',
        // Dug trenches (products.dug_trenches) and their details
        '{0} m as logged': 'бүртгэлээр {0} m', '{0}–{1} m as logged': 'бүртгэлээр {0}–{1} m',
        "{0} m, the view's default, where the log records none": 'бүртгэлд байхгүй хэсэгт харагдацын анхдагч утга {0} m',
        "{0} m, the view's default: the log records none": 'харагдацын анхдагч утга {0} m: бүртгэлд байхгүй',
        'about {0} m': 'ойролцоогоор {0} m', 'row {0}': 'мөр {0}', 'Logged intervals ({0})': 'Бүртгэсэн интервал ({0})',
        "{0} m from where the log places the trench's end": 'бүртгэлийн байршуулсан сувгийн төгсгөлөөс {0} m',
        "{0} m from where the log places the trench's start": 'бүртгэлийн байршуулсан сувгийн эхлэлээс {0} m',
        "{0} m from where the log places chainage {1} m": 'бүртгэлийн байршуулсан сувгийн {1} m зайн цэгээс {0} m',
        'Dug trenches': 'Ухсан суваг', 'Dug trench': 'Ухсан суваг', 'Lithology': 'Чулуулаг',
        'Alteration': 'Хувирал', 'Mineralisation': 'Эрдэсжилт', 'Vein': 'Судал', 'Structure': 'Бүтэц',
        'Left wall': 'Зүүн хана', 'Right wall': 'Баруун хана', 'Both walls': 'Хоёр хана',
        'Bedding': 'Давхаргалал', 'Foliation': 'Фолиаци', 'Fault': 'Хагарал', 'Joint': 'Ан цав',
        'Dyke': 'Дайк', 'Contact': 'Хил', 'Undifferentiated': 'Ялгаагүй',
        'Georeference': 'Газарзүйн байршуулалт', 'Position uncertainty': 'Байршлын тодорхойгүй байдал',
        'Planes drawn': 'Зурсан хавтгай', 'Layout': 'Файлын бүтэц', 'Record': 'Бичлэг',
        'Chainage': 'Сувгийн дагуух зай', 'Chainage drawn': 'Зурсан хэсгийн зай', 'Code': 'Код', 'Name': 'Нэр', 'Intensity': 'Эрчим',
        'Dip direction/dip': 'Уналын азимут/өнцөг', 'Wall': 'Хана', 'Description': 'Тайлбар',
        'Georeference checks': 'Байршуулалтын шалгалт', 'Check points': 'Шалгах цэг',
        'Start': 'Эхлэл', 'End': 'Төгсгөл', 'Files': 'Файлууд', 'File': 'Файл', 'Measured': 'Хэмжсэн',
        'Logged': 'Бүртгэсэн', 'Logged panel': 'Бүртгэсэн хэсэг',
        'At one chainage only ({0}–{1} m): no line can be drawn through it, so a square pit marks its logged panel':
            'Зөвхөн нэг зайн цэгт ({0}–{1} m): түүгээр шугам татах боломжгүй тул бүртгэсэн хэсгийг нь дөрвөлжин нүхээр тэмдэглэсэн',
        'A dug trench logged at one chainage only gives no line to draw it along: a square pit of its width and depth marks its one logged panel, named by its id, and its details say so.':
            'Зөвхөн нэг зайн цэгт бүртгэсэн ухсан сувгийг дагуулан зурах шугам байхгүй: түүний өргөн, гүнтэй дөрвөлжин нүх бүртгэсэн цорын ганц хэсгийг нь тэмдэглэж, дугаараар нь нэрлэсэн бөгөөд дэлгэрэнгүйд нь үүнийг бичсэн.',
        'A historical hole located on its map whose depth was never recorded is drawn as its collar only: a short post standing on the ground at the collar, named as any hole, with nothing drawn below the ground.':
            'Зураг дээр байршил нь тогтоогдсон боловч гүн нь хэзээ ч бүртгэгдээгүй түүхэн цооногийг зөвхөн амсраар нь зурсан: амсар дээр газарт босгосон богино багана, бусад цооногийн адил нэртэй, газрын доор юу ч зураагүй.',
        'Unverified: placed by hand from its drawing': 'Баталгаажаагүй: гар зургаас гараар байршуулсан',
        'Not estimated: the file records no check point': 'Тооцоогүй: файлд шалгах цэг бүртгэгдээгүй',
        'Wall, lithology not coded': 'Хана, чулуулгийг кодлоогүй',
        'Floor and ends, not logged': 'Ёроол ба төгсгөлүүд, бүртгээгүй',
        'no dip': 'уналын өнцөггүй', 'dip outside 0-90 degrees': 'уналын өнцөг 0-90 градусаас гадуур',
        'no dip direction': 'уналын азимутгүй',
        'dip direction outside 0-360 degrees': 'уналын азимут 0-360 градусаас гадуур',
        "Dug trenches are drawn as channels cut into the ground at true scale: a floor at the dug depth and two walls up to the ground, the trench's width apart, hung from the view's ground along the line the trench's log places it on. A log that records no depth or width is drawn at the view's default, and its details and legend say so. Each wall is painted by the lithology logged on it, in the geological map's unit colour where the map holds the code; the floor, and any stretch whose lithology is not coded, are dark earth. Veins and structures are small planes at their measured attitudes. The ground is not drawn over a trench, so close up its channel shows open from any side; far off, where a trench a few metres across is smaller than a pixel, its outline on the ground and a line along it keep a few pixels' width and its label marks its start. A drawing whose georeference is unverified may lie metres from where the trench was dug: its details give the position uncertainty its own check points show.":
            'Ухсан сувгийг газарт ухсан зүсэлт болгон бодит масштабаар зурсан: ухсан гүнд ёроол, газар хүртэл өргөгдсөн хоёр хана, хоорондоо сувгийн өргөнөөр зайтай, сувгийн бүртгэлийн байршуулсан шугамын дагуу харагдацын газраас өлгөсөн. Гүн эсвэл өргөнийг бүртгээгүй бол харагдацын анхдагч утгаар зурж, дэлгэрэнгүй ба тэмдэглэгээнд үүнийг бичсэн. Хана бүрийг түүн дээр бүртгэсэн чулуулгаар будсан бөгөөд геологийн зураг тухайн кодыг агуулж байвал зургийн нэгжийн өнгийг авна; ёроол болон чулуулгийг кодлоогүй хэсэг бараан шороон өнгөтэй. Судал ба бүтцийг хэмжсэн байршлаар нь жижиг хавтгай болгон зурсан. Сувгийн дээгүүр газрыг зурдаггүй тул ойроос суваг нь аль ч талаас ил харагдана; холоос хэдхэн метр өргөн суваг нэг пикселээс жижиг үед газар дээрх хүрээ болон түүний дагуух шугам хэдэн пикселийн өргөнтэй хэвээр үлдэж, нэр нь эхлэлийг заана. Байршуулалт нь баталгаажаагүй зураг сувгийг ухсан газраас хэдэн метрийн зайтай байж болно: түүний дэлгэрэнгүйд өөрийн шалгах цэгүүдээр тодорхойлсон байршлын тодорхойгүй байдлыг өгсөн.',
        // The legend's colour bars of the shells' fixed scales and the sections' stretch, 4 December
        // 2026; drafts.
        'On the same scale as the shells above.': 'Дээрх бүрхүүлүүдтэй ижил шкалаар.', 'geophysics rainbow': 'геофизикийн солонго',
        'Stretch each section': 'Зүсэлт бүрийг өөрийн сунгалтаар',
        "Each section, and each 3-D model's volume, on its own 2nd-98th percentile stretch in its palette's full colour, as the packages draw them.":
            'Зүсэлт бүр болон 3D загвар бүрийн эзлэхүүн өөрийн 2–98-р перцентилийн сунгалттай, палитрын бүрэн өнгөөр, багцуудын зурдагаар.',
        "Off: every section and volume on the fixed scale its quantity's shells are coloured on, in their colours.":
            'Унтраалттай үед: зүсэлт ба эзлэхүүн бүр өөрийн хэмжигдэхүүний бүрхүүлүүдийг будсан тогтмол шкалаар, тэдгээрийн өнгөөр.',
        // A body's characteristics (scene_body_characteristics.ts), in the owner's terms of 8
        // December 2026 where the owner gave them.
        'Geometry and orientation': 'Геометр ба байрлал', 'Physical properties': 'Физик шинж чанар',
        'Continuity and uncertainty': 'Үргэлжлэл ба тодорхой бус байдал', 'What this body is': 'Энэ биет юу болох',
        'Centroid coordinates (X, Y, Z)': 'Төвийн координат (X, Y, Z)', 'Depth to top': 'Дээд хил хүртэлх гүн',
        'Depth to bottom': 'Доод хил хүртэлх гүн', 'Strike azimuth': 'Суналын азимут', 'Dip angle': 'Уналын өнцөг',
        'Dip direction': 'Уналын чиглэл', 'Plunge and trend': 'Шугаман тэнхлэгийн налуу ба чиглэл',
        'Strike length': 'Суналын дагуух урт', 'Down-dip extent': 'Уналын дагуух урт', 'True thickness': 'Жинхэнэ зузаан',
        'Morphology': 'Хэлбэр', 'Morphology basis': 'Хэлбэрийн үндэслэл', 'Principal spans': 'Үндсэн тэнхлэгүүдийн дагуух хэмжээ',
        'Inside the depth of investigation': 'Судалгааны гүнд орох хувь',
        'Inside the other depths of investigation': 'Судалгааны бусад гүнд орох хувь', 'Open at depth': 'Гүндээ нээлттэй',
        'Ensemble': 'Ансамбль', 'Plane spread': 'Хавтгайн тархалт', 'Volume across the cutoffs': 'Хязгаарын утгуудын хоорондох эзлэхүүн',
        'Cell size': 'Нүдний хэмжээ', 'Not a mineralized body': 'Эрдэсжсэн биет биш', 'Not given': 'Өгөөгүй',
        'Orientation': 'Сунал ба унал','Continuity': 'Үргэлжлэл', 'Geometry': 'Геометр', 'Property': 'Шинж чанар',
        'Median': 'Медиан', 'P10–P90': '10–90-р перцентиль', 'Cells read': 'Уншсан нүд', 'Variant': 'Хувилбар',
        'Cells kept': 'Үлдсэн нүд', 'Cutoff {0}': '{0} хязгаарын утга', 'Cut at {0}': '{0}-аар огтолсон','Not drawn': 'Зураагүй',
        'Tabular': 'Хавтан хэлбэртэй', 'Pipe-like': 'Хоолой хэлбэртэй', 'Lenticular': 'Мэшил хэлбэртэй', 'Irregular': 'Жигд бус хэлбэртэй',
        'horizontal': 'хэвтээ', 'shallow dipping': 'бага уналтай', 'moderately inclined': 'налуу', 'steeply inclined': 'их уналтай',
        'very steep': 'эгц уналтай', 'vertical': 'босоо',
        'Geophysical anomaly body': 'Геофизикийн гажлын биет', 'Interpreted geological body': 'Геологийн тайллын биет',
        'Its intermediate span is at least three times its shortest: a sheet (a judgement, as the body inventory classes its bodies).':
            'Дунд тэнхлэгийн дагуух хэмжээ нь хамгийн богинынхоо гурваас доошгүй дахин их: хавтан (биетийн бүртгэлийн ангиллаар; шинжээчийн дүгнэлт).',
        'Its longest span is at least three times its intermediate: a pipe (a judgement, as the body inventory classes its bodies).':
            'Хамгийн урт тэнхлэгийн дагуух хэмжээ нь дунд тэнхлэгийнхээ гурваас доошгүй дахин их: хоолой (биетийн бүртгэлийн ангиллаар; шинжээчийн дүгнэлт).',
        'Its shortest span is at most two thirds of its intermediate but more than a third: flattened (Zingg, 1935), not a sheet.':
            'Хамгийн богино тэнхлэгийн дагуух хэмжээ нь дунд тэнхлэгийнхээ гуравны хоёроос ихгүй боловч гуравны нэгээс их: хавтгайрсан (Зинг, 1935), хавтан биш.',
        'No span is three times the next, and it is not flattened (Zingg, 1935).':
            'Аль ч тэнхлэгийн дагуух хэмжээ дараагийнхаасаа гурав дахин их биш, хавтгайрсан ч биш (Зинг, 1935).',
        "None: open at depth and dipping under 45°, its plane would be the depth of investigation's":
            'Байхгүй: гүндээ нээлттэй, 45°-аас бага уналтай тул хавтгай нь судалгааны гүнийх болно',
        'Defined: shortest axis {0} of the middle': 'Тодорхой: хамгийн богино тэнхлэг нь дунд тэнхлэгийн {0}',
        'Weakly defined: shortest axis {0} of the middle': 'Сул тодорхойлогдсон: хамгийн богино тэнхлэг нь дунд тэнхлэгийн {0}',
        'None: not flattened, its shortest axis {0} of the middle, so it has no plane':
            'Байхгүй: хавтгайрсан биш, хамгийн богино тэнхлэг нь дунд тэнхлэгийн {0} тул хавтгайгүй',
        'weakly defined': 'сул тодорхойлогдсон',
        'None: too few cells to have a shape': 'Байхгүй: хэлбэр тогтооход нүд хэт цөөн',
        'None: no span is 1.5 times the next, so it has no long axis':
            'Байхгүй: аль ч тэнхлэгийн дагуух хэмжээ дараагийнхаасаа 1.5 дахин их биш тул урт тэнхлэггүй',
        "The model cells at or above a shell's level: where the survey measured a contrast, not rock seen.":
            'Бүрхүүлийн түвшинд буюу түүнээс дээш утгатай загварын нүднүүд: судалгаагаар ялгарал хэмжигдсэн газар, нүдээр харсан чулуулаг биш.',
        "A model's body that a deposit-hypotheses run scored against the deposit models: an interpretation of the survey, not rock seen.":
            'Ордын таамаглалын ажиллагаа ордын загваруудтай харьцуулан үнэлсэн загварын биет: судалгааны тайлал, нүдээр харсан чулуулаг биш.',
        'A mineralized body is one that drilled, assayed intervals define; a mineral resource body is never assigned here.':
            'Эрдэсжсэн биетийг зөвхөн өрөмдөж, шинжилгээ хийсэн интервалууд тодорхойлно; ашигт малтмалын баялгийн биетийг энд хэзээ ч оноохгүй.',
        'Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class: they are never taken from geophysics, and under the JORC Code these bodies are exploration information, not a mineral resource.':
            'Тоннаж, агуулга, нягт, агуулагдах металл, авалт, хөрс хуулалтын харьцаа ба баялгийн ангилал: эдгээрийг геофизикээс хэзээ ч гаргахгүй; JORC кодын дагуу эдгээр биет нь хайгуулын мэдээлэл бөгөөд ашигт малтмалын баялаг биш.',
        'One connected piece': 'Нэг холбоотой хэсэг', '{0} groups of cells touching face to face': 'талаараа шүргэлцсэн {0} бүлэг нүд',
        'No clear orientation': 'Тодорхой байрлалгүй',
        'No model of the view interprets its cells': 'Харагдацын аль ч загвар түүний нүднүүдийг тайлдаггүй',
        "Each model's own values in the body's cells, where the model interprets them: the median, and the 10th to 90th percentiles.":
            'Загвар бүрийн өөрийн утга биетийн нүднүүдэд, загвар тэдгээрийг тайлдаг газарт: медиан ба 10–90-р перцентиль.',
        '{0}°, vertical: no trend': '{0}°, босоо: чиглэлгүй', '{0}° towards {1}': '{1} чиглэлд {0}°',
        'Strike {0}, dip {1}° towards {2}': 'Сунал {0}, унал {2} чиглэлд {1}°',
        '{0}; {1} inside the depth of investigation': '{0}; {1} нь судалгааны гүнд', 'Top {0}': 'Дээд хил {0}',
        '{0} thick': '{0} зузаан', '{0}, equant': '{0}, изометр', '{0} × {1} × {2} m, longest first': '{0} × {1} × {2} m, хамгийн уртаас нь эхлэн',
        '{0} of its cells, by {1}': 'нүднүүдийн {0}, {1}-ээр', '{0} by {1}': '{1}-ээр {0}',
        'the reference-pair depth of investigation': 'жишиг загварын хосоор тогтоосон судалгааны гүн',
        'the sensitivity depth of investigation': 'мэдрэмжээр тогтоосон судалгааны гүн',
        "both models' depths of investigation": 'хоёр загварын судалгааны гүн',
        '{0} of its columns end where the model stops interpreting the ground': 'баганануудын {0} нь загвар газрыг тайлахаа больсон хэсэгт төгсдөг',
        "Every member of its model's ensemble holds {0} of its cells": 'Загварын ансамблийн бүх гишүүн нүднүүдийн {0}-ийг агуулдаг',
        '{0} of {1} members draw it, keeping a median {2} of its cells': '{1} гишүүний {0} нь зурдаг, нүднүүдийн медиан {2}-ийг хадгалдаг',
        'None of {0} members draws it': '{0} гишүүний аль нь ч зурдаггүй',
        '{0}° median, {1}° at P90, over the variants that keep a plane': 'хавтгайтай хувилбаруудаар медиан {0}°, P90-д {1}°',
        '{0} times from the highest cutoff to the lowest: at the lower it merges with the ground around it':
            'хамгийн өндөр хязгаараас хамгийн нам хүртэл {0} дахин: нам хязгаарт эргэн тойрныхоо газартай нийлдэг',
        '{0} times from the highest cutoff to the lowest, under the tenfold that would merge it with the ground around it':
            'хамгийн өндөр хязгаараас хамгийн нам хүртэл {0} дахин, эргэн тойрныхоо газартай нийлэх арав дахинаас бага',
        '{0} m cells: no length is known more finely than a cell': '{0} m-ийн нүд: аль ч уртыг нүднээс нарийн мэдэх боломжгүй',
        "Each body's details give its characteristics, read from its own cells as the body inventory reads its bodies: where it lies; its shape from its spans along its principal axes (tabular and pipe-like at three times the next span, a judgement; lenticular and equant after Zingg, 1935); its strike, dip, dip direction, extents and true thickness only where it is tabular and not cut flat by the depth of investigation; the plunge and trend of its long axis only where it has one; what each model of the view reads in its cells; and how far it can be trusted. A deposit-hypothesis body is an interpreted geological body and any other a geophysical anomaly body; none is a mineralized body, which only drilled and assayed intervals define. Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class are not given: they are never taken from geophysics, and the company reports under the JORC Code, under which these bodies are exploration information, not a mineral resource.":
            "Биет бүрийн дэлгэрэнгүйд түүний шинж чанарыг биетийн бүртгэлийн уншдаг аргаар өөрийнх нь нүднүүдээс уншиж өгнө: хаана байрлах; үндсэн тэнхлэгүүдийн дагуух хэмжээнээс тогтоосон хэлбэр (хавтан ба хоолой хэлбэрийг дараагийн хэмжээнээс гурав дахин их байхаар, шинжээчийн дүгнэлтээр; мэшил ба изометр хэлбэрийг Зинг, 1935-ын дагуу); сунал, унал, уналын чиглэл, хэмжээ, жинхэнэ зузааныг зөвхөн хавтан хэлбэртэй бөгөөд судалгааны гүнд хавтгайгаар тасраагүй үед; урт тэнхлэгийн налуу ба чиглэлийг зөвхөн ийм тэнхлэгтэй үед; харагдацын загвар бүр түүний нүднүүдэд юу уншдаг; мөн хэр найдвартай болох. Ордын таамаглалын биет нь геологийн тайллын биет, бусад нь геофизикийн гажлын биет; аль нь ч эрдэсжсэн биет биш: түүнийг зөвхөн өрөмдөж, шинжилгээ хийсэн интервалууд тодорхойлно. Тоннаж, агуулга, нягт, агуулагдах металл, авалт, хөрс хуулалтын харьцаа ба баялгийн ангиллыг өгөхгүй: эдгээрийг геофизикээс хэзээ ч гаргахгүй бөгөөд компани JORC кодын дагуу тайлагнадаг тул эдгээр биет нь хайгуулын мэдээлэл, ашигт малтмалын баялаг биш.",
    };
    // The sentences the pipeline writes into the page around a name or a number. Each {0}, {1}
    // stands for what the sentence holds there, which stays as recorded unless the licence's
    // translations name it.
    const PATTERNS: [string, string][] = [
        ['{0}: 3-D view', '{0}: 3D харагдац'],
        ['magnetic body {0} of the {1} ground survey', '{1} явган зураглалын соронзон биет {0}'],
        ['magnetic body {0} of the flown block {1}', 'агаарын зураглалын {1} блокийн соронзон биет {0}'],
        ["the design's collar in drill calculation {0}", 'өрөмдлөгийн тооцоо {0}-ийн төслийн амсар'],
        ['Surface samples: {0}', 'Гадаргын дээж: {0}'],
        ['Satellite ({0})', 'Хиймэл дагуул ({0})'],
        ['Mineral systems ({0})', 'Ашигт малтмалын систем ({0})'],
        ['Geochemical zonation ({0})', 'Геохимийн бүсчлэл ({0})'],
        ['Geology: {0}', 'Геологи: {0}'],
        ['{0} designed no hole; no proposed hole of it is drawn.', '{0} цооног зураг төсөлдөөгүй; түүний санал болгосон цооног зураагүй.'],
        ['{0} designed no hole; no proposed hole of it is drawn, only its programme trenches ({1}).', '{0} цооног зураг төсөлдөөгүй; түүний санал болгосон цооног зураагүй, зөвхөн хөтөлбөрийн сувгуудыг нь ({1}) зурсан.'],
        ['{0}: no designed hole is a resource or exploration hole by {1}; no proposed hole of it is drawn.', '{0}: {1}-ийн дүнгээр зураг төсөлдсөн цооногуудын аль нь ч нөөцийн эсвэл хайгуулын цооног биш; түүний санал болгосон цооног зураагүй.'],
        ['Sentinel-2 natural colour, {0}', 'Sentinel-2 бодит өнгө, {0}'],
        ['Sentinel-2 natural colour shaded by the terrain, {0}', 'Рельефээр сүүдэрлэсэн Sentinel-2 бодит өнгө, {0}'],
        ['{0}: Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 to 0.3 with the same sRGB gamma and multiplied by the relief shading of {1} (sun 315/45), the light each cell receives over the light flat ground receives, so the ground keeps its relief.', '{0}: Sentinel-2 L2A гадаргын ойлтын коэффициент, B4, B3, B2 сувгууд, тус бүрийг 0-ээс 0.3 хүртэл ижил sRGB гамма засвартай харуулж, {1}-ийн рельефийн сүүдэрлэлтээр (нар 315/45), тухайлбал нүд бүрийн авах гэрлийг хавтгай газрын авах гэрэлд харьцуулсан харьцаагаар үржүүлсэн тул газар рельефээ хадгална.'],
        ['{0}: Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 to 0.3 with the same sRGB gamma, so the colours stay natural.', '{0}: Sentinel-2 L2A гадаргын ойлтын коэффициент, B4, B3, B2 сувгууд, тус бүрийг 0-ээс 0.3 хүртэл ижил sRGB гамма засвартай харуулсан тул өнгө нь бодит хэвээр.'],
        // A magnetic ground image's note (licence_scene.magnetic_field_drapes): its file and run,
        // and for a merged field the cells left blank (magnetic_maps.inferred_note).
        ['{0} of run {1}, as the magnetics package draws it, between the cell centres.', '{1} ажиллагааны {0}, соронзон багцын зурдагаар, нүдний төвүүдийн хооронд.'],
        ['contour every {0}', 'контур {0} тутамд'],
        ['index contour every {0}', 'тэргүүлэх контур {0} тутамд'],
        ["{0} of run {1}, as the magnetics package draws it, between the cell centres. Cells more than {2} m from any reading ({3} ha of {4} ha) are left blank, as on the run's sheets; the GeoTIFF keeps their values.",
            '{1} ажиллагааны {0}, соронзон багцын зурдагаар, нүдний төвүүдийн хооронд. Аль ч уншилтаас {2} m-ээс хол нүднүүдийг ({4} ha-гаас {3} ha) ажиллагааны зургуудын адил хоосон үлдээсэн; GeoTIFF файл тэдгээрийн утгыг хадгална.'],
        ["{0} of run {1}, as the magnetics package draws it, between the cell centres. Cells more than {2} m from any reading ({3} ha) are left blank, as on the run's sheets; the GeoTIFF keeps their values.",
            '{1} ажиллагааны {0}, соронзон багцын зурдагаар, нүдний төвүүдийн хооронд. Аль ч уншилтаас {2} m-ээс хол нүднүүдийг ({3} ha) ажиллагааны зургуудын адил хоосон үлдээсэн; GeoTIFF файл тэдгээрийн утгыг хадгална.'],
        ['{0}: proximity index', '{0}: эх үүсвэрт ойр байдлын индекс'],
        ['{0}: proximity index, contours', '{0}: эх үүсвэрт ойр байдлын индекс, контур'],
        ['{0}: {1} P50, contours', '{0}: {1} P50, контур'],
        ['{0}: P({1} > {2} ppm), contours', '{0}: P({1} > {2} ppm), контур'],
        ['{0} (median of the mapped cells)', '{0} (зураглагдсан нүднүүдийн медиан)'],
        ['{0} ({1}th percentile of the mapped cells)', '{0} (зураглагдсан нүднүүдийн {1}-р перцентиль)'],
        ['probability {0}', 'магадлал {0}'],
        ['Bayes factor {0} against barren ground (positive evidence)', 'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор {0} (эерэг нотолгоо)'],
        ['Bayes factor {0} against barren ground (strong evidence)', 'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор {0} (хүчтэй нотолгоо)'],
        ['Bayes factor {0} against barren ground (very strong evidence)', 'Хүдэржилтгүй чулуулагтай харьцуулсан Байесийн фактор {0} (маш хүчтэй нотолгоо)'],
        ['relative weight {0}', 'харьцангуй жин {0}'],
        ['{0}: {1} P50', '{0}: {1} P50'],
        ['{0}: P({1} > {2} ppm)', '{0}: P({1} > {2} ppm)'],
        ['{0}: groups of its assemblage anomalous', '{0}: хам бүрдлийн аномальтай бүлгүүд'],
        ['{0}: candidate areas ({1})', '{0}: боломжит талбайнууд ({1})'],
        ['Silica trend axes ({0})', 'Цахиуржилтын чиглэлийн тэнхлэгүүд ({0})'],
        ['{0} of {1} groups anomalous', '{1} бүлгээс {0} нь аномальтай'],
        ['at least {0} groups anomalous', 'дор хаяж {0} бүлэг аномальтай'],
        ['{0} at most {1}', '{0} ≤ {1}'],
        ['Relief shading of {0} on its own cells, one pixel a cell, drawn bilinearly: a picture, not data.', 'Рельефийн сүүдэрлэлт, эх растер {0}, түүний өөрийн нүдээр: нэг нүдэнд нэг пиксел, хоёр шугаман интерполяцаар зурсан: өгөгдөл биш, газрын дүрслэл.'],
        ['Relief shading of {0} on blocks of {1} by {1} of its cells, each the mean of its block, drawn bilinearly: the view draws at most {2} pixels a side.',
            'Рельефийн сүүдэрлэлт, эх растер {0}, түүний {1}×{1} нүдний блокоор, блок бүр нүднүүдийнхээ дундаж, хоёр шугаман интерполяцаар зурсан: харагдац нэг талдаа хамгийн ихдээ {2} пиксел зурна.'],
        ["Shell surfaces: a shell at a fixed level is contoured on its model as inverted and left as contoured; a shell at a percentile on its model smoothed by a Gaussian of one cell, its surface then smoothed by {0} Taubin iterations (pass band {1}). A shell and its solid inside the depth of investigation are contoured on a grid {2} times finer than their model's cells, interpolated linearly between their centres, the solid smoothed as its shell is, so where the ground, the footprint, the core depth or the sensitivity floor ends a body both close at the face of the last cell they wrap; a shell its run contoured on its model's own cells closes at that cell's centre instead. Each shell's details say how its own surface was drawn.",
            'Биетийн гадарга: тогтмол түвшний биетийг урвуу бодлогын загвар дээр нь шууд контурлаж, гадаргыг контурласан хэвээр үлдээнэ; перцентилийн биетийг нэг нүдний Гауссын шүүлтүүрээр тэгшитгэсэн загвар дээр контурлаж, дараа нь гадаргыг Таубины шүүлтүүрийн {0} давталтаар (нэвтрүүлэх зурвас {1}) тэгшитгэнэ. Биет болон судалгааны гүн доторх түүний цул хэсгийг загварын нүднээс {2} дахин нарийн, нүдний төвүүдийн хооронд шугаман интерполяцласан тор дээр контурлаж, цул хэсгийг биетийнх нь адил тэгшитгэнэ; иймээс газрын гадарга, ажиллагааны хамрах хүрээ, цөмийн гүн эсвэл мэдрэмжийн доод хязгаар биетийг таслах газарт хоёулаа ороосон сүүлийн нүднийхээ хилд хаагдана; ажиллагаа нь загварын өөрийн нүдэн дээр контурласан биет харин тэр нүдний төвд хаагдана. Биет бүрийн дэлгэрэнгүйд өөрийн гадарга хэрхэн зурагдсаныг заана.'],
        ["Each line on its own 2nd-98th percentile stretch ({0}); the black line is the run's depth of investigation. Interpolated linearly between cell centres for display (resistivity in log10); the values are the model's cells'.",
            'Шугам бүр өөрийн 2–98-р перцентилийн сунгалттай ({0}); хар шугам нь ажиллагааны судалгааны гүн. Дэлгэцэнд харуулахын тулд нүдний төвүүдийн хооронд шугаман интерполяцласан (хувийн цахилгаан эсэргүүцлийг log10-аар); утгууд нь загварын нүднүүдийнх.'],
        ["On the fixed scale its quantity's shells are drawn on ({0}); the black line is the run's depth of investigation. Interpolated linearly between cell centres for display; the values are the model's cells'.",
            'Хэмжигдэхүүнийхээ бүрхүүлүүдийг зурсан тогтмол шкалаар ({0}); хар шугам нь ажиллагааны судалгааны гүн. Дэлгэцэнд харуулахын тулд нүдний төвүүдийн хооронд шугаман интерполяцласан; утгууд нь загварын нүднүүдийнх.'],
        ["pXRF ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence ({1} ppm).",
            'pXRF ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн аномалийн босгоос дээш ({1} ppm).'],
        ["pXRF ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence (none drawn).",
            'pXRF ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн аномалийн босгоос дээш (тогтоогоогүй).'],
        ["laboratory ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence ({1} ppm).",
            'лаборатори ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн аномалийн босгоос дээш ({1} ppm).'],
        ["laboratory ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence (none drawn).",
            'лаборатори ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн аномалийн босгоос дээш (тогтоогоогүй).'],
        ["{0}; the population's own stretch. Grey: below detection. Larger: above the population's fence ({1} ppm).",
            '{0}; түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн аномалийн босгоос дээш ({1} ppm).'],
        ["{0}; the population's own stretch. Grey: below detection. Larger: above the population's fence (none drawn).",
            '{0}; түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн аномалийн босгоос дээш (тогтоогоогүй).'],
        ["{0}, between the run's common limits for the quantity.", '{0}, ажиллагааны тухайн хэмжигдэхүүнд нийтлэг хязгаарын хооронд.'],
        ["{0}; each band stretched between the run's limits ({1}).", '{0}; суваг бүрийг ажиллагааны хязгаарын хооронд сунгасан ({1}).'],
        ["Cells short of the system's minimum of {0} groups are faint; a group is anomalous above its own percentile inside the area.",
            'Системийн доод хэмжээ болох {0} бүлэгт хүрээгүй нүднүүд бүдэг; бүлэг нь талбай доторх өөрийн перцентилээс дээш бол аномальтай.'],
        ['Ground and hillshade: {0}, the raster the 2-D packages draw on.', 'Газрын гадарга ба рельефийн сүүдэрлэлт: {0}, 2D багцуудын суурь растер.'],
        ['Colours follow the shared colour standard {0}: every shell is coloured by its value on one fixed logarithmic scale for the whole view (susceptibility and magnetisation amplitude, striped, on the geophysics rainbow from 0.00001 to 0.1 SI; chargeability on plasma from 1 to 100 mV/V; resistivity, and a conductor by its resistivity, on viridis from 1 to 100,000 ohm m), in the lightness and strength of colour the deposit bodies share, and so is every IP section, unless Stretch each section, in the legend, draws each on its own stretch in its palette\'s full colour; magnetic field maps, sections and slices the geophysics rainbow, magnetic derivatives RdBu_r, and every concentration, the core pXRF classes too, YlOrRd.',
            'Өнгө нь нийтлэг өнгөний стандарт {0}-ийг мөрдөнө: бүрхүүл бүрийг утгаар нь бүх харагдацад нэг тогтмол логарифм шкалаар будна (соронзон мэдрэмж ба соронзлолын далайц, судалтай, — геофизикийн солонгон дээр 0.00001-ээс 0.1 SI хүртэл; цэнэглэгдэх чадвар — plasma дээр 1-ээс 100 mV/V хүртэл; хувийн цахилгаан эсэргүүцэл, мөн дамжуулагчийг эсэргүүцлээр нь — viridis дээр 1-ээс 100,000 ohm m хүртэл), ордын биетүүдийн нийтлэг гэрэлтэлт ба өнгөний ханалтаар; ӨТ-ийн зүсэлт бүрийг мөн ийм шкалаар ийм өнгөөр будна, харин тэмдэглэгээн дэх «Зүсэлт бүрийг өөрийн сунгалтаар» сонголт зүсэлт бүрийг өөрийн сунгалтаар палитрын бүрэн өнгөөр зурна; соронзон орны зургууд, зүсэлт ба хэвтээ зүсэлт — геофизикийн солонго, соронзон уламжлалууд — RdBu_r, бүх агуулга, цөмийн pXRF ангиуд мөн — YlOrRd.'],
        ['{0}, historical register analyses', '{0}, түүхэн бүртгэлийн шинжилгээ'],
        ['{0}, core pXRF on the {1} scale (composites)', '{0}, кернийн pXRF, {1} шкалаар (нийлмэл дээж)'],
        ['{0}, {1} core pXRF (as read)', '{0}, {1} кернийн pXRF (уншсанаар)'],
        ['Alteration: {0} (logged)', 'Хувирал: {0} (бүртгэсэн)'],
        ['Model check: {0} ({1})', 'Загварын шалгалт: {0} ({1})'],
        ['{0} source record(s)', '{0} эх бичлэг'],
        ['{0} and {1}: no magnetic body shares a cell with a chargeable body; the nearest lie {2} m apart.',
            '{0} ба {1}: аль ч соронзон биет цэнэглэгдэх биеттэй нүд хуваалцдаггүй; хамгийн ойрынх нь {2} m зайтай.'],
        ['{0} and {1}: no magnetic body shares a cell with a chargeable body, though the nearest touch.',
            '{0} ба {1}: аль ч соронзон биет цэнэглэгдэх биеттэй нүд хуваалцдаггүй, гэвч хамгийн ойрынх нь хүрэлцэнэ.'],
        ['{0} and {1}: no coincidence, since {2} draws no body at its level.', '{0} ба {1}: давхцал алга, учир нь {2} өөрийн түвшинд биет зурдаггүй.'],
        ['These inversions carry no complete sensitivity ensemble, so how certain their bodies are is not drawn: {0}.',
            'Эдгээр урвуу бодлого бүрэн мэдрэмжийн ансамбльгүй тул биетүүд нь хэр тодорхой болохыг зураагүй: {0}.'],
        ['Deposit maps ({0})', 'Ордын зураг ({0})'],
        ['Drill programme ({0})', 'Өрөмдлөгийн хөтөлбөр ({0})'],
        ['Where a vehicle can drive, as the drill calculation found it over {0} m cells: from the open plain beyond the licence or a declared track, between neighbouring cells no steeper than {1}° along its way and {2}° across it. A collar or trench is reachable where its cell is reached. Drawn cell for cell as the run wrote it.',
            'Өрөмдлөгийн тооцоо {0} m нүдээр тогтоосноор тээврийн хэрэгсэл явж чадах газар: тусгай зөвшөөрлийн гаднах задгай тал эсвэл тодорхойлсон замаас эхлэн, явах чиглэлдээ {1}°, хөндлөн {2}°-аас эгц биш хөрш нүднүүдээр. Амсар эсвэл сувгийн нүдэнд хүрдэг бол түүнд хүрэх боломжтой. Ажиллагааны бичсэнээр нүд нүдээр нь зурсан.'],
        ["The ground's slope across {0} m as the drill calculation reads it for a collar, worked out with its own function on the terrain its collars stand on at the centre of each {1} m cell, and drawn cell for cell in classes at the run's limits: a collar may stand on ground no steeper than {2}°, and a vehicle drives between cells no steeper than {3}° along its way and {4}° across it. The pointer reads a cell's slope.",
            'Өрөмдлөгийн тооцоо амсарт уншдаг шиг {0} m зайн дахь газрын налуу: амсрууд нь байрлах рельеф дээр тооцооны өөрийн функцээр {1} m нүд бүрийн төвд тооцоолж, ажиллагааны хязгаараар ангилан нүд нүдээр нь зурсан: амсар {2}°-аас эгц биш газарт байрлаж болох ба тээврийн хэрэгсэл явах чиглэлдээ {3}°, хөндлөн {4}°-аас эгц биш нүднүүдээр явна. Заагч нүдний налууг уншина.'],
        ["The ground's slope across {0} m as the drill calculation reads it for a collar, worked out with its own function on the terrain its collars stand on at the centre of each {1} m cell, and drawn cell for cell in classes at the run's limit: a collar may stand on ground no steeper than {2}°. The pointer reads a cell's slope.",
            'Өрөмдлөгийн тооцоо амсарт уншдаг шиг {0} m зайн дахь газрын налуу: амсрууд нь байрлах рельеф дээр тооцооны өөрийн функцээр {1} m нүд бүрийн төвд тооцоолж, ажиллагааны хязгаараар ангилан нүд нүдээр нь зурсан: амсар {2}°-аас эгц биш газарт байрлаж болно. Заагч нүдний налууг уншина.'],
        // The collar slope's classes' ranges (scene_sites.slope_classes); a middle class's
        // range is numbers alone.
        ['Up to {0}°', '{0}° хүртэл'], ['Over {0}°', '{0}°-аас эгц'],
        ['{0} families', '{0} бүлэг'],
        ['Deposit-hypothesis bodies not drawn, since no run of the view holds their model: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь харагдацын аль ч ажиллагаа тэдгээрийн загварыг агуулдаггүй: {0}.'],
        ['Deposit-hypothesis bodies not drawn, since their model could not be read: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь тэдгээрийн загварыг уншиж чадсангүй: {0}.'],
        ['Deposit-hypothesis bodies not drawn, since their model now draws other ground than the run scored: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь тэдгээрийн загвар одоо ажиллагааны үнэлснээс өөр газрыг зурж байна: {0}.'],
        ['Deposit-hypothesis bodies not drawn, since their cells make no closed surface: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь тэдгээрийн нүднүүд битүү гадарга үүсгэдэггүй: {0}.'],
        ['Deposit-hypothesis bodies not drawn, since their run ranks no deposit model for them: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь ажиллагаа тэдгээрт ордын аль ч загварыг эрэмбэлээгүй: {0}.'],
        ['Trench log {0} could not be read and is not drawn; Scene_Facts.json gives the reason.',
            'Сувгийн бүртгэл {0}-г уншиж чадаагүй тул зураагүй; шалтгааныг Scene_Facts.json-д бичсэн.'],
        ["The historical holes of the register of record, {0}, each stand where the drilling specification its placement names places it, on the nominal straight path that specification's calculation spreads its plausible positions around, collared on the view's terrain; their logs are the register's descriptions, each classed into the first rock unit whose word it holds, and their register analyses are shown in ppm.",
            'Мөрдөх бүртгэл болох {0}-ийн түүхэн цооног бүрийг байршуулалтынх нь нэрлэсэн өрөмдлөгийн тодорхойлолтын байрлуулсан газарт, тэр тодорхойлолтын тооцооны боломжит байрлалуудыг тойруулан тараасан нэрлэсэн шулуун замаар, харагдацын газрын гадарга дээр амсарлан зурсан; бүртгэл нь бүртгэлийн тодорхойлолтууд бөгөөд тус бүрийг үгийг нь агуулсан эхний чулуулгийн нэгжид ангилсан, бүртгэлийн шинжилгээг ppm-ээр харуулсан.'],
        ['Historical hole {0} is in the register of record but is not drawn, since no placement locates it; Scene_Facts.json gives the reason.',
            'Түүхэн цооног {0} мөрдөх бүртгэлд байгаа боловч аль ч байршуулалт байршлыг нь тогтоодоггүй тул зураагүй; шалтгааныг Scene_Facts.json-д бичсэн.'],
        ["Historical hole {0} is on the historical maps but is not drawn, since no placement lists it and no drilling specification's extent holds it; Scene_Facts.json gives the reason.",
            'Түүхэн цооног {0} түүхэн зураг дээр байгаа боловч аль ч байршуулалт түүнийг жагсаагаагүй, аль ч өрөмдлөгийн тодорхойлолтын хүрээ түүнийг агуулдаггүй тул зураагүй; шалтгааныг Scene_Facts.json-д бичсэн.'],
        ['rock unit read from the description by the rock units declared with {0}', '{0}-тэй хамт тодорхойлсон чулуулгийн нэгжүүдээр тодорхойлолтоос уншсан чулуулгийн нэгж'],
        ["Trench {0} could not be placed on the view's ground and is not drawn; Scene_Facts.json gives the reason.",
            'Суваг {0}-г харагдацын газарт байршуулж чадаагүй тул зураагүй; шалтгааныг Scene_Facts.json-д бичсэн.'],
        // The footnote of the asterisk after the id of a hole or trench kept though no site met
        // the collar slope limit and the vehicle reach (collar_sites.site_footnote).
        ["* No site for this hole meets the {0}° collar slope and vehicle-access limits ({1}° along a vehicle's way, {2}° across it): its collar stands on steep ground, or on ground no vehicle reaches from open ground or a declared track (a hilltop or a ridge ringed by steep slopes). Access must be built, or the site checked in the field, before it is drilled.",
            '* Энэ цооногийн аль ч байршил амсрын {0}°-ын налуу болон тээврийн хэрэгслийн хүртээмжийн хязгаарыг (явах чиглэлдээ {1}°, хөндлөн {2}°) хангахгүй: амсар нь эгц налуу дээр, эсвэл задгай газар болон тодорхойлсон замаас ямар ч тээврийн хэрэгсэл хүрэхгүй газарт (эгц налуугаар хүрээлэгдсэн толгой эсвэл нуруун дээр) байрлана. Өрөмдөхөөс өмнө зам гаргах, эсвэл байршлыг хээрт шалгах шаардлагатай.'],
        ['* No site for this hole meets the {0}° collar slope limit: its collar stands on steep ground. Access must be built, or the site checked in the field, before it is drilled.',
            '* Энэ цооногийн аль ч байршил амсрын {0}°-ын налуугийн хязгаарыг хангахгүй: амсар нь эгц налуу дээр байрлана. Өрөмдөхөөс өмнө зам гаргах, эсвэл байршлыг хээрт шалгах шаардлагатай.'],
        // The limits of the hole a deposit-body hole kept beyond them breaks
        // (collar_sites.limit_flags), and the footnote of its asterisk.
        ['longer than the {0} m maximum', '{0} m дээд уртаас урт'],
        ['within {0} m of {1}', '{1}-аас {0} m-ийн дотор'],
        ["* No design for this hole meets every limit of the hole search (the collar slope and vehicle access, the {0} m maximum hole length, the declared rigs and the {1} m separation from other holes): it is the best design found with them set aside, the licence boundary held, and its flag names each limit it breaks. Access must be built or the site checked in the field, and the hole's length, rig and separation checked, before it is drilled.",
            '* Энэ цооногийн аль ч төсөл цооногийн хайлтын бүх хязгаарыг (амсрын налуу ба тээврийн хэрэгслийн хүртээмж, цооногийн {0} m дээд урт, тодорхойлсон өрмийн машинууд, бусад цооногоос {1} m зай) хангахгүй: эдгээрийг түр орхиж, тусгай зөвшөөрлийн хилийг баримтлан олсон хамгийн сайн төсөл бөгөөд тэмдэглэгээ нь зөрчсөн хязгаар бүрийг нэрлэнэ. Өрөмдөхөөс өмнө зам гаргах эсвэл байршлыг хээрт шалгах, мөн цооногийн урт, өрмийн машин, зайг шалгах шаардлагатай.'],
        ["* No line for this trench meets the vehicle-access limits ({0}° along a vehicle's way, {1}° across it): no vehicle reaches any point of it from open ground or a declared track (a hilltop or a ridge ringed by steep slopes). Access must be built, or the site checked in the field, before it is dug.",
            '* Энэ сувгийн аль ч шугам тээврийн хэрэгслийн хүртээмжийн хязгаарыг (явах чиглэлдээ {0}°, хөндлөн {1}°) хангахгүй: задгай газар болон тодорхойлсон замаас ямар ч тээврийн хэрэгсэл түүний аль ч цэгт хүрэхгүй (эгц налуугаар хүрээлэгдсэн толгой эсвэл нуруун дээр). Ухахаас өмнө зам гаргах, эсвэл байршлыг хээрт шалгах шаардлагатай.'],
    ];
    // The compass letters, kept out of the dictionary so that a one-letter data name (a map unit
    // S, a log class N) is never read as a direction.
    const LETTERS: Record<string, string> = {N: 'Х', S: 'Ө', E: 'З', W: 'Б'};
    const COMPILED = PATTERNS.map(([from, to]) => {
        const order: number[] = [];
        const source = from.split(/(\{\d\})/).map(piece => {
            const slot = /^\{(\d)\}$/.exec(piece);
            if (slot) { order.push(+slot[1]); return '(.+?)'; }
            return piece.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        }).join('');
        return {pattern: new RegExp(`^${source}$`, 's'), order, to};
    });
    // The page joins a label's parts with ' · ' (an area and a group, a channel and how it was
    // drawn), and so does the pipeline; a whole the dictionary does not hold is read part by part.
    const JOIN = ' · ';
    const KEY = 'mining-pipeline.scene.language';
    // The language the reader last chose in any view, which the browser keeps; null where none
    // was chosen or the browser keeps nothing.
    function saved() {
        try { const code = localStorage.getItem(KEY); return code === 'mn' || code === 'en' ? code : null; } catch { return null; }
    }
    // The page's load bar speaks before the scene, and with it the project's translations, has
    // been read, so the language is the reader's from the start. A reader who has never chosen
    // reads Mongolian (the owner's request of 7 December 2026).
    let language: string = saved() || 'mn', project: Record<string, Record<string, string> | undefined> = {}, listeners: ((code: string) => void)[] = [];
    function configure(scene: {translations?: Record<string, Record<string, string>>} | null | undefined) {
        project = (scene && scene.translations) || {};
        language = saved() || language;
    }
    function named(value: string) { return (project[language] || {})[value] || value; }
    function lookup(value: string): string | undefined {
        const own = (project[language] || {})[value];
        if (own) return own;
        if (language !== 'mn') return undefined;
        if (MN[value]) return MN[value];
        for (const {pattern, order, to} of COMPILED) {
            const match = pattern.exec(value);
            if (match) return to.replace(/\{(\d)\}/g, (_, slot: string) => named(match[order.indexOf(+slot) + 1]));
        }
        return undefined;
    }
    function t(text: string): string;
    function t(text: string | null | undefined): string | null | undefined;
    function t(text: string | null | undefined) {
        if (language === 'en' || text == null) return text;
        const value = String(text), whole = lookup(value);
        if (whole !== undefined) return whole;
        return value.includes(JOIN) ? value.split(JOIN).map(part => lookup(part) ?? part).join(JOIN) : value;
    }
    // One of the page's sentences with its {0}, {1} filled in order by ``values``, which the
    // caller gives as they are to be shown.
    function format(template: string, ...values: unknown[]) {
        const text = (language === 'mn' && MN[template]) || template;
        return text.replace(/\{(\d)\}/g, (_, slot: string) => String(values[+slot] ?? ''));
    }
    function letter(code: string) { return (language === 'mn' && LETTERS[code]) || code; }
    /** ``value`` as text that HTML shows as it is: every word the page writes into its markup,
        translated or recorded, goes through it. */
    function escapeHTML(value: unknown) {
        return String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'} as Record<string, string>)[c]!);
    }
    /** What ``make`` gives with the page in the language ``code``, the reader's choice and the
        listeners left as they are: the layer tree's filter finds a layer by its name in either
        language. */
    function during<T>(code: string, make: () => T): T {
        const own = language;
        language = code;
        try { return make(); } finally { language = own; }
    }
    function set(code: string | undefined) {
        if (code !== 'en' && code !== 'mn') return;
        language = code;
        try { localStorage.setItem(KEY, code); } catch {}
        for (const listener of listeners) listener(code);
    }
    return {configure, t, format, letter, escapeHTML, set, during, onChange: (listener: (code: string) => void) => listeners.push(listener), get language() { return language; }};
})();
