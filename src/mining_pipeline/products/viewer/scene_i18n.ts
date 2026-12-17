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
        // The Glossary panel (SceneGlossary), whose terms the page carries in both languages.
        'Glossary': 'Нэр томьёоны тайлбар', "Glossary: what the view's words mean": 'Нэр томьёоны тайлбар: харагдацын үгсийн утга',
        'Draft: these explanations await review by a company geologist.': 'Ноорог: эдгээр тайлбар компанийн геологичийн хяналтыг хүлээж байна.',
        'Draft': 'Ноорог', 'Search the glossary': 'Нэр томьёо хайх', 'No term matches.': 'Тохирох нэр томьёо алга.',
        'Why it matters': 'Яагаад чухал вэ', 'What it does not mean': 'Юу гэсэн үг биш вэ', 'Sources': 'Эх сурвалжууд',
        // The action bar (scene_panels.ts) and the panel it opens
        'Panels': 'Самбарууд', 'Layers': 'Давхаргууд', 'Details': 'Дэлгэрэнгүй', 'Close the panel': 'Самбарыг хаах',
        'No layer shown has a legend.': 'Харуулж буй давхаргуудад тэмдэглэгээ байхгүй.',
        'One layer shown lies outside the view and is not listed.': 'Харуулж буй нэг давхарга харагдацаас гадуур байгаа тул жагсаагүй.',
        '{0} layers shown lie outside the view and are not listed.': 'Харуулж буй {0} давхарга харагдацаас гадуур байгаа тул жагсаагүй.',
        // What the status bar reads under the pointer (scene_page cursorReading), 2 December 2026; drafts.
        'Terrain': 'Газрын гадарга', 'image': 'зураг',
        '{0} m below ground': 'газраас {0} m доош', '{0} m above ground': 'газраас {0} m дээш', 'at the ground': 'газрын гадарга дээр',
        // The toolbar's search box (scene_search.ts), 2 December 2026; drafts.
        'Search the view': 'Харагдацаас хайх', 'Find a hole, trench, body or line': 'Цооног, суваг, биет эсвэл шугам хайх',
        'Matches': 'Олдсон зүйлс', 'No feature matches': 'Тохирох объект алга', 'IP line': 'ӨТ шугам', 'Section': 'Огтлол',
        // The legend's entries as switches (scene_legend.ts), 2 December 2026; drafts.
        'A press on an entry hides its layers; another shows them again.': 'Тэмдэглэгээн дээр дарвал түүний давхаргууд нуугдана; дахин дарвал буцаж харагдана.',
        'Show the hidden entries ({0})': 'Нуусан тэмдэглэгээнүүдийг харуулах ({0})',
        // The hover cards (scene_hover.ts), 2 December 2026, and what lies under the pointer, 14 December 2026; drafts.
        'Move the pointer over a hole, trench, body or line for a card of its name and key values, listing whatever else lies under the pointer, which {0} steps through; a click opens the details of the one the card shows, and the layer tree opens them too.':
            'Цооног, суваг, биет эсвэл шугам дээр заагчийг аваачвал нэр ба гол утгуудыг нь харуулсан карт гарч, заагчийн доор байгаа бусад зүйлсийг жагсаана; {0} товчоор тэдгээрийг ээлжлэн харна. Дарвал картын харуулж буй зүйлийн дэлгэрэнгүй нээгдэнэ; давхаргын мод ч мөн нээнэ.',
        'Under the pointer, nearest first: {0} / {1}. {2}: next, Shift+{2}: back': 'Заагчийн доор, ойроос нь эхлэн: {0} / {1}. {2}: дараагийнх, Shift+{2}: өмнөх',
        'Step through the features under the pointer; with Shift, back': 'Заагчийн доорх зүйлсийг ээлжлэн харах; Shift-тэй бол буцааж',
        // The guide on a first open (scene_guide.ts), 14 December 2026; drafts.
        'What the view shows': 'Харагдацад юу харагдах вэ', 'Anomaly bodies': 'Гажлын биетүүд', 'Model shells': 'Загварын бүрхүүлүүд', 'Pointer': 'Заагч',
        "The bodies a deposit-hypotheses run ranked, each drawn on the cells of the inversion model it was found in and labelled with its rank in its area, its leading deposit model and that model's support ratio. B lists them by rank.":
            'Ордын таамаглалын ажиллагааны эрэмбэлсэн биетүүд; тус бүрийг илэрсэн урвуу бодлогын загварын нүднүүд дээр нь зурж, талбай дахь эрэмбэ, тэргүүлэх ордын загвар болон тэр загварын дэмжлэгийн харьцаагаар шошголсон. B товч тэдгээрийг эрэмбээр нь жагсаана.',
        "The surfaces of an inversion model at one level of its property, such as susceptibility or chargeability. They open hidden; an anomaly body is a piece of a shell of its inversion, and that shell's details name the bodies it holds.":
            'Урвуу бодлогын загварын шинж чанарын (жишээ нь соронзон мэдрэх чадвар эсвэл цэнэглэгдэх чадвар) нэг түвшний гадаргууд. Тэдгээр нуугдсан байдлаар нээгдэнэ; гажлын биет нь өөрийн урвуу бодлогын бүрхүүлийн нэг хэсэг бөгөөд тэр бүрхүүлийн дэлгэрэнгүйд агуулсан биетүүдийг нэрлэнэ.',
        'Drilled holes along their surveyed paths and proposed holes along their planned ones; their details give what was recorded along them.':
            'Өрөмдсөн цооногийг хэмжсэн замаар нь, санал болгож буй цооногийг төлөвлөсөн замаар нь зурна; тэдгээрийн дагуу бүртгэсэн зүйлс дэлгэрэнгүйд нь бий.',
        'Move the pointer over a feature for a card of it, and click it for its details.': 'Объект дээр заагчийг аваачвал түүний карт гарна; дарвал дэлгэрэнгүй нь нээгдэнэ.',
        'What the colour and the glow mean': 'Өнгө ба гэрэлтэлт юуг илэрхийлэх вэ', 'Glow': 'Гэрэлтэлт',
        'Filled in the colour of their leading deposit model, as the legend shows; with Colour bodies by deposit model off, under Display, in the colour of what was measured: chargeability yellow, magnetics red.':
            'Тэмдэглэгээнд үзүүлсэнчлэн тэргүүлэх ордын загварынхаа өнгөөр будагдана; Харагдац доорх «Биетүүдийг ордын загвараар будах»-ыг унтраавал хэмжсэн хэмжигдэхүүний өнгөөр: цэнэглэгдэх чадвар шар, соронзон улаан.',
        "Coloured by their level on their quantity's fixed scale, so one colour is one value in every shell and area.":
            'Хэмжигдэхүүнийхээ тогтмол өнгөний шкал дээрх түвшнээрээ будагдах тул нэг өнгө нь бүх бүрхүүл, талбайд нэг утгыг илэрхийлнэ.',
        "A body glows white as strongly as its leading deposit model's weighted support ratio against barren ground: none below {0}, faint from {1} (positive evidence), bright from {2} (strong), brightest from {3} (very strong). The glow says how strong the evidence is, not how much metal a body holds.":
            'Биет нь тэргүүлэх ордын загварынхаа хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцааны хэрээр цагаанаар гэрэлтэнэ: {0}-аас бага бол гэрэлтэхгүй, {1}-аас бүдэг (эерэг нотолгоо), {2}-оос тод (хүчтэй), {3}-аас эхлэн хамгийн тод (маш хүчтэй). Гэрэлтэлт нь нотолгоо хэр хүчтэйг харуулна, биетэд хэр их металл байгааг биш.',
        'How to read the scores': 'Үнэлгээг хэрхэн унших вэ',
        "How many times better a body's evidence fits its leading deposit model than barren ground, each kind of evidence weighted by its reliability, so it is not a Bayes factor; its bands follow Kass and Raftery's (1995) categories for one as a convention. The bodies of each area are ranked by it.":
            'Нотолгооны төрөл бүрийг найдвартай байдлаар нь жинлэхэд биетийн нотолгоо хүдэржилтгүй чулуулгаас илүү тэргүүлэх ордын загварт хэдэн дахин сайн тохирохыг илэрхийлнэ; тиймээс Байесийн фактор биш, зэрэглэлүүд нь Kass, Raftery (1995)-ийн Байесийн факторт өгсөн ангиллыг тохиролцоо болгон дагана. Талбай бүрийн биетүүдийг үүгээр эрэмбэлнэ.',
        "Each model's share of the weight among the models its run scored, barren ground among them. They rest on assumed starting weights (the licence's priors) and on drafted likelihoods, so they are not a calibrated chance.":
            'Ажиллагааны үнэлсэн загваруудын (хүдэржилтгүй чулуулаг үүнд багтана) нийт жин дэх загвар бүрийн хувь. Тэдгээр нь таамагласан эхлэлийн жин (тусгай зөвшөөрлийн априори магадлал) болон төсөл үнэний хувь бүхий функцуудад тулгуурладаг тул шалгаж тохируулсан магадлал биш.',
        'Exploration results': 'Хайгуулын үр дүн',
        'Under the JORC Code these are exploration results: a geophysical anomaly is not mineralisation, a body is not a deposit, and no score here is a chance that a deposit exists.':
            'JORC кодын дагуу эдгээр нь хайгуулын үр дүн: геофизикийн гажил нь хүдэржилт биш, биет нь орд биш бөгөөд энд байгаа ямар ч үнэлгээ орд байх магадлал биш.',
        'Close the guide': 'Танилцуулгыг хаах', 'Show the guide': 'Танилцуулгыг харуулах', 'Next': 'Дараах', 'Done': 'Дууслаа',
        // The ranked anomaly bodies (scene_body_list.ts), 14 December 2026; drafts.
        'Ranked anomaly bodies': 'Эрэмбэлсэн гажлын биетүүд', 'Show or hide the ranked anomaly bodies': 'Эрэмбэлсэн гажлын биетүүдийг харуулах эсвэл нуух',
        'Leading model': 'Тэргүүлэх загвар', 'Support ratio': 'Дэмжлэгийн харьцаа', 'Barren weight': 'Хүдэржилтгүйн жин', '{0} body': '{0} биет', '{0} bodies': '{0} биет',
        "Its rank in its area, by its leading deposit model's weighted support ratio against barren ground": 'Талбай дахь эрэмбэ нь, тэргүүлэх ордын загварынх нь хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар',
        "The body's id in the body inventory": 'Биетийн бүртгэл дэх дугаар', 'Its leading deposit model': 'Тэргүүлэх ордын загвар нь',
        "The leading deposit model's weighted support ratio against barren ground": 'Тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа',
        "Barren ground's relative weight among the models scored": 'Үнэлсэн загваруудын дундах хүдэржилтгүй чулуулгийн харьцангуй жин',
        'Its recorded depth to top below the ground': 'Газрын гадаргаас доош бүртгэсэн оройн гүн', 'Its volume, counted on its model cells': 'Загварын нүднүүдээр тоолсон эзэлхүүн',
        "The deposit-hypothesis bodies as their run ranked them: within each detail area a body's footprint overlaps most, and the bodies that overlap none together, by the leading deposit model's weighted support ratio against barren ground. Bodies of equal ratio share a rank, and the next rank skips as many; a body's label carries the same rank. Their support ratios and weights are exploration results, not a chance of a deposit. A heading sorts the bodies of every area; a row goes to its body.":
            'Ажиллагааны эрэмбэлсэн ордын таамаглалын биетүүд: биетийн ул мөр хамгийн их давхцсан нарийвчилсан талбай бүрийн дотор, аль нэг талбайтай давхцаагүй биетүүдийг хамтад нь, тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар. Ижил харьцаатай биетүүд нэг эрэмбэтэй бөгөөд дараагийн эрэмбэ тэдний тоогоор алгасна; биетийн шошго ижил эрэмбийг заана. Тэдгээрийн дэмжлэгийн харьцаа ба жин нь хайгуулын үр дүн бөгөөд орд байх магадлал биш. Гарчиг дээр дарвал талбай бүрийн биетүүдийг эрэмбэлнэ; мөр дээр дарвал биет рүү нь очно.',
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
        "The page's address records the view (the camera, the vertical exaggeration, the language, the panel open and the layers shown), so a copy of it, or Copy link, opens the same view on another reader's page; it follows the view as it changes without adding to the browser's history.": 'Хуудасны хаяг харагдацыг (камер, босоо томруулалт, хэл, нээлттэй самбар ба харуулж буй давхаргууд) бичдэг тул түүний хуулбар буюу Холбоос хуулах товч өөр уншигчийн хуудсанд ижил харагдацыг нээнэ; хаяг нь харагдац өөрчлөгдөхөд дагаж өөрчлөгдөх боловч хөтчийн түүхэнд нэмэгддэггүй.',
        "The status bar names what is drawn nearest the eye under the pointer: the terrain, a shell or body with its area, a geological surface, a trench or a drill hole by its id, and on a section cut through a 3-D model the value of the model cell holding the point. An IP line's section and a sample layer carry only their colours on the page, so the bar names them as an image.": 'Төлөвийн мөр заагчийн доор нүдэнд хамгийн ойр зурагдсан зүйлийг нэрлэнэ: газрын гадарга, биет эсвэл бүрхүүлийг талбайн хамт, геологийн гадаргуу, суваг эсвэл өрмийн цооногийг дугаараар нь, 3D загварыг огтолсон огтлол дээр цэгийг агуулсан загварын нүдний утгыг. ӨТ шугамын огтлол ба дээжийн давхарга хуудсанд зөвхөн өнгөө агуулдаг тул мөр тэдгээрийг зураг гэж нэрлэнэ.',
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
        'Reduced to the pole (nT)': 'Туйлд шилжүүлсэн орон (nT)',
        'walking survey': 'явган зураглал', 'flown survey': 'агаарын зураглал',
        'merged field': 'нэгтгэсэн орон',
        'degrees': 'градус', 'reflectance': 'ойлтын коэффициент', 'gamma': 'гамма',
        'Drilling': 'Өрөмдлөг', 'Drill holes': 'Өрмийн цооног', 'recorded': 'бүртгэгдсэн', 'proposed': 'төлөвлөсөн',
        'Label historical holes': 'Түүхэн цооногийн нэрийг харуулах', 'Historical trenches': 'Түүхэн суваг',
        'Geophysics': 'Геофизик', '3-D models': '3D загвар',
        'within the depth of investigation': 'судалгааны гүнд',
        'Sections': 'Огтлол', 'Geochemistry': 'Геохими',
        'Ground opacity': 'Газрын тод байдал', 'None': 'Байхгүй',
        // The picture laid on the ground (licence_scene.ground_picture) and its legend.
        'Ground': 'Газар', 'Satellite image (Sentinel-2 natural colour)': 'Хиймэл дагуулын зураг (Sentinel-2 байгалийн өнгө)',
        'Run {0}': 'Ажиллагаа {0}',
        // The magnetic grids that may lie on the ground over the satellite image
        // (licence_scene.magnetic_pictures) and their legend.
        'Grey relief': 'Саарал рельеф',
        'Magnetic grids over the ground': 'Газар дээрх соронзон торууд',
        "Drawn at {0}% opacity over the ground, so its colours are mixed with those beneath it; at 100% they are its scale's.":
            'Газар дээр {0}% тод байдлаар зурсан тул өнгө нь доорх өнгөтэй холилдоно; 100%-д шкалынхаа өнгөтэй тохирно.',
        'The magnetic anomaly bodies cut from these models are under Deposit hypotheses; listed here are the models themselves.':
            'Эдгээр загвараас тасалсан соронзон гажлын биетүүд «Ордын таамаглал» хэсэгт байна; энд загварууд өөрсдөө жагсаагдсан.',
        'The IP anomaly bodies cut from these models are under Deposit hypotheses; listed here are the models themselves.':
            'Эдгээр загвараас тасалсан ӨТ-ийн гажлын биетүүд «Ордын таамаглал» хэсэгт байна; энд загварууд өөрсдөө жагсаагдсан.',
        'Residual total magnetic intensity (nT)': 'Үлдэгдэл бүрэн соронзон орны эрчим (nT)',
        'Tilt derivative (degrees)': 'Хазайлтын уламжлал (градус)',
        'Walking survey': 'Явган зураглал', 'Airborne survey': 'Агаарын зураглал',
        'Merged UAV and walking field': 'Нисгэгчгүй онгоц ба явган зураглалын нэгтгэсэн орон',
        'Merged field of all flown blocks': 'Бүх нислэгийн блокийн нэгтгэсэн орон',
        "The magnetic grids under Ground are data, not pictures: each one switched on is laid over the satellite image or the grey relief at its own opacity, each of its cells a block of its own colour on the colour scale the magnetics package draws it on, never blended with its neighbours, and lit by the same sun as the relief, so at full opacity its colours are the bar's on flat ground. Where its run marked a merged cell inferred, and beyond the grid, what lies beneath it shows.":
            'Газар хэсгийн соронзон торууд нь дүрс зураг биш, өгөгдөл: асаасан тор бүр хиймэл дагуулын зураг эсвэл саарал рельеф дээр өөрийн тод байдлаар тавигдах бөгөөд нүд бүр нь соронзон багцын зурдаг өнгөний шкалаар өөрийн өнгийн блок, хөршүүдтэйгээ холилдохгүй, рельефийн адил нарны гэрлээр гэрэлтэх тул бүрэн тод үед өнгө нь хавтгай газар дээр шкалын өнгөтэй тохирно. Ажиллагаа нэгтгэсэн нүдийг таамагласан гэж тэмдэглэсэн газар ба торноос гадна доор нь байгаа зүйл харагдана.',
        'Taken from the equivalent-source model on a terrain-draped surface.': 'Газрын хэлбэрийг дагасан гадарга дээр эквивалент эх үүсвэрийн загвараас авсан.',
        'A Fourier operator on the field predicted on a terrain-draped surface, taken as level.': 'Газрын хэлбэрийг дагасан гадарга дээр тооцсон оронд хэрэглэсэн Фурьегийн оператор; гадаргыг хэвтээ гэж үзсэн.',
        'Gridded by equivalent sources onto one constant-elevation surface above every reading, so the field is upward-continued relative to the lower readings and the shortest wavelengths they recorded are smoothed; the grid is not the field at each reading\'s height.':
            'Эквивалент эх үүсвэрээр бүх хэмжилтээс дээш нэг тогтмол өндрийн гадарга дээр торлосон тул доод хэмжилтүүдтэй харьцуулахад орон дээш үргэлжлүүлэгдэж, тэдгээрийн бүртгэсэн хамгийн богино долгионууд тэгширсэн; тор нь хэмжилт бүрийн өндөр дэх орон биш.',
        'That assumption is not accepted for this survey (rtp_assumption_supported is false: no measured magnetic properties of the survey\'s rocks, such as their remanence, support it), so remanent magnetisation may move or invert the anomalies on this sheet.':
            'Энэ зураглалд уг таамаглалыг хүлээн аваагүй (rtp_assumption_supported худал: үүнийг батлах чулуулгийн хэмжсэн соронзон шинж чанар, тухайлбал үлдэгдэл соронзлол байхгүй) тул үлдэгдэл соронзлол энэ хуудсан дээрх гажлуудыг шилжүүлж эсвэл урвуулж болзошгүй.',
        'Contains modified Copernicus Sentinel data': 'Өөрчилсөн Copernicus Sentinel өгөгдөл агуулсан',
        'Contains modified Copernicus Sentinel data.': 'Өөрчилсөн Copernicus Sentinel өгөгдөл агуулсан.',
        "Presentation only: the satellite image, under Ground, is laid on the terrain over its own extent and lit by the same sun as the grey relief, in linear light over the light flat ground receives, as the packages shade their satellite backgrounds: flat ground keeps the picture's colours, a slope turned to the sun brightens and one turned away darkens, so the relief still reads. Close up each of its pixels is a block of its own colour, never blended with its neighbours, as a model's cells are; far off they are averaged; the ground beyond it, and wherever it holds no value, is grey. It fades with the ground.":
            "Зөвхөн дүрслэл: Газар хэсгийн хиймэл дагуулын зургийг газрын гадарга дээр өөрийнх нь хүрээнд тавьж, саарал рельефийг гэрэлтүүлдэг нарны гэрлээр, багцууд хиймэл дагуулын суурь зургаа сүүдэрлэдэгтэй адилаар шугаман гэрэлд хавтгай газрын авах гэрэлд харьцуулан гэрэлтүүлнэ: хавтгай газар зургийн өнгөө хадгалж, нар руу харсан налуу гэгээрч, эсрэг харсан налуу бараандана, ингэснээр рельеф харагдсаар байна. Ойроос пиксел бүр нь загварын нүдний адил хөршүүдтэйгээ холилдолгүй өөрийн өнгөтэй блок байх ба алсаас дундажлана; түүний хүрээнээс гадна болон утгагүй газар бүрт газар саарал байна. Газрын хамт бүдгэрнэ.",
        'Remote sensing': 'Зайнаас тандан судлал',
        'Sub-areas': 'Участик', 'IP lines': 'ӨТ шугамууд',
        'Licence boundary': 'Тусгай зөвшөөрлийн хил', 'Licence-wide': 'Тусгай зөвшөөрлийн хэмжээнд', 'Display': 'Харагдац',
        'Vertical exaggeration': 'Босоо томруулалт', 'Opacity of bodies and shells': 'Биет ба бүрхүүлийн тод байдал',
        'Ground grid and coordinates': 'Газрын тор ба координат', 'Floor': 'Ёроол',
        'Depth-to-top droppers': 'Оройн гүний шугам',
        'Animate camera moves': 'Камерын шилжилтийг зөөлөн харуулах',
        'On: the camera glides to a body it focuses on and back. Off, as when the computer asks for reduced motion: it moves there at once.':
            'Асаалттай: камер төвлөрөх биет рүү болон буцахдаа зөөлөн гулсана. Унтраалттай (компьютер хөдөлгөөнийг багасгахыг хүссэн үед мөн адил): шууд шилжинэ.',
        'below ground': 'газраас доош', 'Other': 'Бусад',
        'Geology': 'Геологи', 'LOCAL metres': 'ДОТООД метр', 'no geospatial alignment': 'газарзүйн уялдаагүй',
        'Relative origin grid (not ground)': 'Харьцангуй эхлэлийн тор (газар биш)',
        'No display trajectory: collar or trajectory coordinates are incomplete. Inspect source records:':
            'Харуулах замнал алга: амсар эсвэл замналын координат дутуу. Эх бичлэгийг шалгах:',
        'top {0} m below ground': 'орой газраас доош {0} m', 'within DOI {0}%': 'судалгааны гүнд {0}%',
        'within sensitivity DOI {0}%': 'мэдрэмжийн судалгааны гүнд {0}%',
        'Loading selected context…': 'Сонгосон давхаргыг ачаалж байна…',
        'The selected context could not be loaded or verified. Toggle it off and on to retry.': 'Сонгосон давхаргыг ачаалж эсвэл шалгаж чадсангүй. Дахин оролдохын тулд унтрааж асаана уу.',
        'Loading the layers switched on…': 'Асаасан давхаргуудыг ачаалж байна…',
        'A layer switched on could not be loaded or verified. Switch it off and on to retry.': 'Асаасан давхаргыг ачаалж эсвэл шалгаж чадсангүй. Дахин оролдохын тулд унтрааж асаана уу.',
        // Models
        'Magnetic susceptibility': 'Соронзон мэдрэх чадвар', 'Magnetisation amplitude (MVI)': 'Соронзлолын далайц (MVI)',
        // The stage of the inversion that made an MVI model (audit of 13cc647d, MAG-08).
        'Magnetisation amplitude (MVI, {0})': 'Соронзлолын далайц (MVI, {0})',
        'smooth Cartesian': 'гөлгөр Декартын шат', 'sparse spherical': 'сийрэг бөмбөрцгийн шат',
        'stage not recorded': 'шат бүртгэгдээгүй',
        'Chargeability': 'Цэнэглэгдэх чадвар', 'Resistivity': 'Хувийн цахилгаан эсэргүүцэл',
        'Conductivity': 'Цахилгаан дамжуулах чанар',
        'chargeable threshold': 'цэнэглэгдэлтийн босго', 'fixed cutoff': 'тогтмол босго',
        'airborne magnetics': 'агаарын соронзон хайгуул', 'ground magnetics': 'явган соронзон хайгуул',
        'magnetics': 'соронзон хайгуул', '3-D IP': '3D ӨТ',
        '3-D IP conductors': '3D ӨТ: дамжуулагч биетүүд', '3-D IP resistors': '3D ӨТ: эсэргүүцэл ихтэй биетүүд',
        '3-D IP chargeable ground by resistivity': '3D ӨТ: цэнэглэгдэх бүс, эсэргүүцлээр ангилсан',
        'Chargeable, conductive': 'Цэнэглэгдэх, дамжуулагч', 'Chargeable, resistive': 'Цэнэглэгдэх, эсэргүүцэл ихтэй',
        // Ground labels and the floor
        'Relative origin plane — not observed ground': 'Харьцангуй эхлэлийн хавтгай — ажигласан газар биш',
        "A level floor at RL {0} under everything drawn. Each body is drawn down to its own model's core depth ({1} m below ground for this view's magnetic models); a part whose base is flat there was cut by that limit, not by geology.":
            'Бүх зурагласан зүйлийн доор {0} өндөрт хэвтээ ёроол. Биет бүрийг өөрийн загварын цөмийн гүн хүртэл зурсан (энэ харагдацын соронзон загваруудад газраас доош {1} m); тэнд ёроол нь хавтгай болсон хэсгийг геологи биш, энэ хязгаар таслав.',
        "A level floor at RL {0} under everything drawn. Each body is drawn down to its own model's core depth; a part whose base is flat there was cut by that limit, not by geology.":
            'Бүх зурагласан зүйлийн доор {0} өндөрт хэвтээ ёроол. Биет бүрийг өөрийн загварын цөмийн гүн хүртэл зурсан; тэнд ёроол нь хавтгай болсон хэсгийг геологи биш, энэ хязгаар таслав.',
        // Legends
        '{0} to {1} {2}': '{0}–{1} {2}', 'low to high, each on its own stretch': 'багаас их рүү, тус бүр өөрийн сунгалттай',
        'linear': 'шугаман', 'log': 'логарифм', 'symmetric': 'тэгш хэмтэй', 'centred': 'төвлөрсөн', 'cyclic': 'үечилсэн',
        '{0} scale': '{0} шкал', 'linear scale': 'шугаман шкал',
        'illumination': 'гэрэлтүүлэг', 'score': 'оноо', 'ratio': 'харьцаа', 'probability': 'магадлал', 'fraction of sill': 'хязгаарын хэсэг',
        'dashed': 'тасархай',
        'DC/IP line': 'ӨТ шугам', 'trench': 'суваг', 'silica trend axis': 'цахиуржилтын чиглэлийн тэнхлэг',
        'no indicator observes any group': 'аль ч бүлгийг ажиглах үзүүлэлт алга', 'observed, not anomalous': 'ажиглагдсан, аномальгүй',
        'anomalous': 'аномальтай', 'no indicator': 'үзүүлэлт алга',
        'contours': 'контур',
        // About. The first is the status a page written before 11 December 2026 records, which
        // said nothing of the shells the view contoured itself, for such a page drawn by this
        // viewer (view_frames.with_viewer).
        'sealed runs drawn; nothing recalculated': 'битүүмжилсэн ажиллагаануудыг зурсан; юуг ч дахин тооцоогүй',
        'sealed runs drawn': 'битүүмжилсэн ажиллагаануудыг зурсан',
        'sealed runs drawn; the shells their runs did not draw contoured by the view': 'битүүмжилсэн ажиллагаануудыг зурсан; ажиллагаа нь зураагүй бүрхүүлүүдийг харагдац өөрөө контурласан',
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
        'LOCAL metres; no licence or model alignment.': 'ДОТООД метр; тусгай зөвшөөрөл, загвартай уялдаагүй.',
        'Point pXRF observations are not interval grades; logged lengths are not true widths. Path and display extent are assumptions or recorded log coverage, not an end-of-hole declaration.':
            'Цэгийн pXRF ажиглалт нь интервалын агуулга биш; бүртгэсэн урт нь жинхэнэ зузаан биш. Зам ба харуулах урт нь таамаглал эсвэл бүртгэлийн хамрах хүрээ бөгөөд цооногийн төгсгөлийн мэдэгдэл биш.',
        'Terrain support: {0} of {1} grid nodes within source coverage, {2} of them read between source cells; {3} nodes outside it filled for display, and the cells touching them not drawn. Display terrain is not planning evidence.':
            'Газрын гадаргын дэмжлэг: торын {1} зангилаанаас {0} нь эх өгөгдлийн хүрээнд, үүнээс {2} нь эх нүднүүдийн хооронд уншсан; хүрээнээс гадуурх {3} зангилааг харуулахын тулд нөхсөн бөгөөд тэдгээрт хүрэх нүднүүдийг зураагүй. Харуулсан газрын гадарга нь төлөвлөлтийн нотолгоо биш.',
        'Drawn ground': 'Зурсан газрын гадарга', 'None: the collar lies beyond the terrain grid': 'Байхгүй: амсар газрын гадаргын торын гадна байна',
        'Not drawn here: the terrain does not cover this cell': 'Энд зураагүй: газрын гадаргын өгөгдөл энэ нүдийг хамраагүй',
        'Recorded elevation less the drawn ground': 'Бүртгэсэн өндрөөс зурсан газрын гадаргыг хассан нь',
        'Terrain at the collar': 'Амсар дахь газрын гадарга', 'Read between DEM cells (bilinear)': 'Өндрийн загварын нүднүүдийн хооронд уншсан (хоёр шугаман)',
        'DEM cell values': 'Өндрийн загварын нүдний утга',
        'Terrain: {0}–{1} m elevation': 'Газрын гадарга: {0}–{1} m өндөр',
        'Too few lines to invert on their own, so this block has no bodies.': 'Дангаараа урвуу бодлого хийхэд шугам хангалтгүй тул энэ блокт биет алга.',
        'Shells show alternative thresholds of each model. Flat caps can mark the terrain or model limits.': 'Биетүүд загвар бүрийн өөр өөр босгыг харуулна. Хавтгай таг нь газрын гадарга эсвэл загварын хязгаарыг заасан байж болно.',
        // The depth of investigation, beyond which a body's cells are drawn faint.
        'Depth of investigation': 'Судалгааны гүн',
        'below the depth of investigation': 'судалгааны гүнээс доош',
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
        "Sections through the 3-D models (Slice) and their volumes (Volume) are drawn from the models' own cells, each on its model's own 2nd-98th percentile stretch in its palette's full colour, as the packages draw them, or, with Stretch each section switched off in the legend, on the shells' fixed scale. A section is drawn as its model's cells: each point the value of the cell holding it, each cell a flat block of its own value's colour, nothing interpolated, over every cell holding a value in its run's footprint above its core depth, up to the ground; the cells beyond the depth of investigation are drawn faint and its black line steps along their boundary with the cells inside it. A volume draws each cell at or above its cutoff whole, at its own size, the cells beyond the depth of investigation faint, and leaves out what the shells leave out: cells above the ground, below the core depth, outside the footprint, below the sensitivity floor or held at a bound of the inversion. A volume's count of cells and cubic metres measure model cells, not tonnage or a resource.":
            "3D загваруудын огтлол (Огтлол) ба эзлэхүүнийг (Эзлэхүүн) загваруудын өөрсдийн нүднээс, багцуудын зурдгийн адил тус бүрийг загварынхаа өөрийн 2–98-р перцентилийн сунгалттай, палитрын бүрэн өнгөөр, эсвэл тайлбар дахь «Зүсэлт бүрийг өөрийн сунгалтаар»-ыг унтраасан үед бүрхүүлүүдийн тогтмол шкалаар зурна. Огтлолыг загварынх нь нүднүүдээр зурна: цэг бүр түүнийг агуулсан нүдний утгатай, нүд бүр өөрийн утгын өнгөтэй хавтгай блок, юу ч интерполяцлаагүй, ажиллагааныхаа хамрах хүрээнд цөмийн гүнээс дээш утгатай бүх нүдэн дээр газрын гадарга хүртэл; судалгааны гүнээс цаашх нүднүүдийг бүдгээр зурж, хар шугам нь тэдгээр ба гүн доторх нүднүүдийн заагаар шатлан явна. Эзлэхүүн хязгаарын утгад хүрсэн буюу түүнээс дээш нүд бүрийг бүтнээр нь, өөрийн хэмжээгээр, судалгааны гүнээс цаашхыг нь бүдгээр зурж, бүрхүүлүүдийн орхидог зүйлийг орхино: газраас дээш, цөмийн гүнээс доош, хамрах хүрээнээс гадуур, мэдрэмжийн доод хязгаараас доош эсвэл инверсийн хязгаарт тогтсон нүднүүд. Эзлэхүүний нүдний тоо ба шоо метр нь загварын нүдийг хэмжинэ; тонн эсвэл нөөц биш.",
        "Drawn as its model's cells: each cell a flat block of its own value's colour, nothing interpolated, over every cell of its run up to the ground. The cells beyond the depth of investigation are faint and the black line steps along their boundary with the cells inside it; the section goes on below it.":
            "Загварынхаа нүднүүдээр зурсан: нүд бүр өөрийн утгын өнгөтэй хавтгай блок, юу ч интерполяцлаагүй, ажиллагааныхаа бүх нүдэн дээр газрын гадарга хүртэл. Судалгааны гүнээс цаашх нүднүүд бүдэг бөгөөд хар шугам тэдгээр ба гүн доторх нүднүүдийн заагаар шатлан явна; огтлол түүнээс доош үргэлжилнэ.",
        // The note of a page written before 14 December 2026, when the shells that are bodies
        // opened shown, for such a page drawn by this viewer (view_frames.with_viewer).
        "A joint 3-D IP model also draws its chargeable ground split by the resistivity around it: the chargeability at or above its chargeable threshold in the cells below the model's median resistivity (chargeable, conductive) and in those at or above it (chargeable, resistive). The page opens on the shells that are bodies: each model's shell at the level its bodies are cut at and its shells at higher levels. Its shells below that level, a magnetisation amplitude model beside its susceptibility model, the conductors, resistors and chargeable ground by resistivity, the certain cores and widest extents and the resistivity sections are context, each one tick away. Where a model's lines measured chargeability over two decay windows, each window's lines are fitted on their own on the one resistivity, and their shells are named by those lines and drawn at their own levels.":
            "Хамтарсан 3D ӨТ загвар нь цэнэглэгдэх бүсээ хүрээлэх хувийн эсэргүүцлээр нь ангилж бас зурна: загварын эсэргүүцлийн медианаас бага нүднүүд дэх цэнэглэгдэлтийн босгоос дээш цэнэглэгдэх чадвар (цэнэглэгдэх, дамжуулагч), медиантай тэнцүү буюу их нүднүүд дэх нь (цэнэглэгдэх, эсэргүүцэл ихтэй). Хуудас биет болох бүрхүүлүүдээр нээгдэнэ: загвар бүрийн биетүүдээ огтолсон түвшний бүрхүүл ба түүнээс дээш түвшний бүрхүүлүүд. Тэр түвшнээс доорх бүрхүүлүүд, соронзон мэдрэмжийн загварын хажуудах соронзлолын далайцын загвар, дамжуулагч, эсэргүүцэл ихтэй хэсгүүд ба эсэргүүцлээр ангилсан цэнэглэгдэх бүс, тодорхой цөм ба хамгийн өргөн хүрээ, эсэргүүцлийн огтлолууд нь орчны мэдээлэл бөгөөд тус бүрийг нэг товшилтоор асаана. Загварын шугамууд цэнэглэгдэх чадварыг хоёр өөр унтралтын цонхоор хэмжсэн бол цонх тус бүрийн шугамуудыг нэг эсэргүүцэл дээр тус тусад нь тааруулж, бүрхүүлүүдийг тэдгээр шугамын нэрээр нэрлэж, өөрсдийн түвшинд зурна.",
        "A joint 3-D IP model also draws its chargeable ground split by the resistivity around it: the chargeability at or above its chargeable threshold in the cells below the model's median resistivity (chargeable, conductive) and in those at or above it (chargeable, resistive). Every shell, its certain core and widest extent and each section's resistivity are hidden when the page opens, each one tick away: a shell is the model drawn at one of its levels, not an anomaly body, and carries no deposit hypothesis. The anomaly bodies, each drawn from a piece of a shell with its deposit hypothesis, are shown under Deposit hypotheses. Where a model's lines measured chargeability over two decay windows, each window's lines are fitted on their own on the one resistivity, and their shells are named by those lines and drawn at their own levels.":
            "Хамтарсан 3D ӨТ загвар нь цэнэглэгдэх бүсээ хүрээлэх хувийн эсэргүүцлээр нь ангилж бас зурна: загварын эсэргүүцлийн медианаас бага нүднүүд дэх цэнэглэгдэлтийн босгоос дээш цэнэглэгдэх чадвар (цэнэглэгдэх, дамжуулагч), медиантай тэнцүү буюу их нүднүүд дэх нь (цэнэглэгдэх, эсэргүүцэл ихтэй). Бүх бүрхүүл, тэдгээрийн тодорхой цөм ба хамгийн өргөн хүрээ, мөн огтлол бүрийн хувийн эсэргүүцэл хуудас нээгдэхэд нуугдсан байх бөгөөд тус бүрийг нэг товшилтоор асаана: бүрхүүл гэдэг нь загварыг түүний нэг түвшинд зурсан дүрс бөгөөд гажлын биет биш, ордын таамаглал агуулаагүй. Бүрхүүлийн хэсгээс ордын таамаглалтайгаа зурсан гажлын биетүүд Ордын таамаглал бүлэгт харагдана. Загварын шугамууд цэнэглэгдэх чадварыг хоёр өөр унтралтын цонхоор хэмжсэн бол цонх тус бүрийн шугамуудыг нэг эсэргүүцэл дээр тус тусад нь тааруулж, бүрхүүлүүдийг тэдгээр шугамын нэрээр нэрлэж, өөрсдийн түвшинд зурна.",
        "The model's own 2nd-98th percentile stretch over its cells inside the depth of investigation that the view's solids hold, in its palette's full colour, as the packages draw it; values beyond it take its end colours.":
            'Загварын өөрийн 2–98-р перцентилийн сунгалт, харагдацын биетүүдийн хамардаг судалгааны гүн доторх нүднүүдээр нь, палитрын бүрэн өнгөөр, багцуудын зурдгийн адил; үүнээс гадуурх утгууд төгсгөлийн өнгөө авна.',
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
        'Values drawn': 'Зурсан утгууд', '{0} cells, {1} m³': '{0} нүд, {1} m³',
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
        'Drill calculation': 'Өрөмдлөгийн тооцоо', 'Rigs': 'Өрмийн машинууд',
        '{0}, whose region the hole is aimed at': '{0} — цооног түүний муж руу чиглэсэн',
        "The view holds no record of the run's rigs": 'Харагдацад тооцооны өрмийн машинуудын бүртгэл алга', 'The run declared no rigs': 'Тооцоо өрмийн машин тодорхойлоогүй',
        '{0} drill it at {1}': '{0} үүнийг {1} хэмжээгээр өрөмдөнө', 'None at {0}: {1}': '{0} хэмжээгээр аль нь ч өрөмдөхгүй: {1}',
        'flatter than {0}°': '{0}°-аас хэвгий', 'steeper than {0}°': '{0}°-аас эгц', 'longer than its {0} m': 'өөрийн {0} m-ээс урт', 'drills no {0}': '{0} өрөмддөггүй',
        // The summary line before the download: each rule passed or broken, joined into one sentence
        'As sketched: {0}.': 'Ноорог ёсоор: {0}.', '{0} not read': '{0} уншигдаагүй',
        'Read by the drill calculation, which holds a collar to at most {0}°': 'Өрмийн тооцоо уншдаг бөгөөд амсрыг {0}°-аас ихгүй налуутай газарт байрлуулна',
        'collar slope': 'амсрын налуу', 'vehicle reach': 'тээврийн хэрэгслийн хүртээмж', 'rigs': 'өрмийн машинууд',
        'reached by a vehicle': 'тээврийн хэрэгсэл хүрнэ',
        'drilled by {0}': '{0} өрөмдөнө', 'no rig declared': 'өрмийн машин тодорхойлоогүй',
        'no rig can drill {0}° (flatter than {1}°)': 'аль ч өрмийн машин {0}°-аар өрөмдөж чадахгүй ({1}°-аас хэвгий)',
        'no rig can drill {0}° (steeper than {1}°)': 'аль ч өрмийн машин {0}°-аар өрөмдөж чадахгүй ({1}°-аас эгц)',
        'no rig can drill {0} m of {1} (at most {2} m)': 'аль ч өрмийн машин {1} хэмжээгээр {0} m өрөмдөж чадахгүй (дээд тал нь {2} m)',
        'no rig can drill {0}° and {1} m': 'аль ч өрмийн машин {0}°, {1} m цооног өрөмдөж чадахгүй',
        'inside the licence': 'тусгай зөвшөөрлийн дотор', 'collar outside the licence': 'амсар тусгай зөвшөөрлийн гадна',
        'the trace leaves the licence': 'цооногийн зам тусгай зөвшөөрлөөс гарна', 'no licence boundary in this view': 'энэ харагдацад тусгай зөвшөөрлийн хил алга',
        'Shell or body': 'Бүрхүүл эсвэл биет', 'Along the hole, m': 'Цооногийн дагуу, m', 'Vertical depth, m': 'Босоо гүн, m',
        'Crosses none of the shells and bodies shown.': 'Харуулж буй бүрхүүл, биетүүдийн алийг нь ч дайрахгүй.',
        // Which parts of a crossing lie within or beyond the depth of investigation, 14 December 2026; drafts.
        'beyond the depth of investigation': 'судалгааны гүнээс цааш',
        'judged by the run that formed the body': 'биетийг үүсгэсэн ажиллагаа үнэлсэн', 'not judged in this view': 'энэ харагдацад үнэлээгүй',
        'A stretch beyond the depth of investigation lies in cells the readings constrain too weakly to draw as a body, which the view draws faint.':
            'Судалгааны гүнээс цаашх хэсэг нь хэмжилт биет болгон зурахуйц хангалттай тодорхойлдоггүй нүднүүдэд оршдог бөгөөд харагдац тэдгээрийг бүдгээр зурна.',
        'A deposit-hypothesis body or coincidence volume carries no depth of investigation of its own cells: the run that formed it kept only the model cells its rules admit, and the view does not judge them again.':
            'Ордын таамаглалын биет эсвэл давхцлын эзлэхүүн өөрийн нүднүүдийн судалгааны гүнийг агуулдаггүй: түүнийг үүсгэсэн ажиллагаа зөвхөн өөрийн дүрмээр зөвшөөрсөн загварын нүднүүдийг авсан бөгөөд харагдац тэдгээрийг дахин үнэлэхгүй.',
        '{0} shells or bodies shown are still loading and are not counted yet.': 'Харуулж буй {0} бүрхүүл эсвэл биет ачаалагдаж байгаа тул хараахан тооцоогүй.',
        'Download for the drill calculation': 'Өрөмдлөгийн тооцоонд зориулж татах',
        'Each hole needs its id and drill region, and no two holes may share an id.': 'Цооног бүрд дугаар ба өрөмдлөгийн муж хэрэгтэй; хоёр цооног нэг дугаартай байж болохгүй.',
        "A preview, not a score: the drill calculation scores a hole once it is declared in its specification (designs.declared), as it scores its own designs on the region the hole names: a target volume, near miss, deposit-hypothesis body or best exploration ground. The crossings are read from the bodies this view draws. The view does not carry the calculation's terrain, so the collar's slope is left to the calculation, which holds it to the limit it gives; the rigs are those it declared.":
            'Энэ нь урьдчилсан харагдац бөгөөд үнэлгээ биш: цооногийг өрөмдлөгийн тооцооны тодорхойлолтод бүртгэсний дараа тооцоо түүнийг заасан муж дээрх өөрийн хувилбаруудыг үнэлдэг шигээ үнэлнэ; муж нь зорилтот эзлэхүүн, зорилтод ойртсон газар, ордын таамаглалын биет эсвэл хамгийн сайн хайгуулын газар байна. Дайрах хэсгүүдийг энэ харагдацын зурсан биетүүдээс уншина. Харагдац тооцооны гадаргын загварыг агуулдаггүй тул амсрын налууг тооцоо өөрийн заасан хязгаараар шалгана; өрмийн машинууд нь тооцооны тодорхойлсон машинууд байна.',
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
        'Model class': 'Загварын ангилал', 'Runs': 'Ажиллагаанууд', 'Drill run': 'Өрөмдлөгийн тооцооны ажиллагаа', 'Field id': 'Хээрийн дугаар', 'Design': 'Зураг төсөл',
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
        '{0} > {1} {2}: expected share {3} of the length, least likely bin {4}; expected {5} {2}': '{0} > {1} {2}: уртын хүлээгдэх хувь {3}, хамгийн бага магадлалтай хэсэг {4}; хүлээгдэх {5} {2}',
        'galena (Pb)': 'галенит (Pb)', 'sphalerite (Zn)': 'сфалерит (Zn)', 'chalcopyrite (Cu)': 'халькопирит (Cu)', 'molybdenite (Mo)': 'молибденит (Mo)',
        'silver in galena and sulphosalts (Ag)': 'галенит ба сульфосолийн доторх мөнгө (Ag)', 'gold with pyrite and arsenopyrite (Au)': 'пирит, арсенопириттэй алт (Au)',
        'scheelite (W)': 'шеелит (W)', 'cassiterite (Sn)': 'касситерит (Sn)', 'bismuthinite (Bi)': 'висмутин (Bi)', 'pyrite (Fe)': 'пирит (Fe)',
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
        // What a class of the collar slope allows (scene_sites.SLOPE_ALLOWS)
        'a collar may stand': 'амсар байрлаж болно',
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
        '{0}: {1}, support ratio {2} against barren ground': '{0}: {1}, хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа {2}',
        'Through the body': 'Биетийг дайрах хэсэг', '{0}–{1} m along the hole, {2} m inside': 'цооногийн дагуу {0}–{1} m, биет дотор {2} m',
        'Share of its deviated paths through the body': 'Биетийг дайрах хазайх чиглэлүүдийн хувь',
        'Other bodies crossed': 'Дайрах бусад биетүүд',
        'Proposed drill hole: not a target': 'Санал болгож буй өрмийн цооног: зорилт биш',
        'Ground tested': 'Шалгах газар',
        // Proposed trenches
        'Proposed trenches': 'Санал болгож буй сувгууд',
        'Proposed trench': 'Санал болгож буй суваг', 'Proposed trench: not a target': 'Санал болгож буй суваг: зорилт биш',
        'Tests': 'Шалгах зүйл', 'Target volume {0}': 'Зорилтот эзлэхүүн {0}',
        'Near miss {0}: not a target': 'Зорилтод ойртсон газар {0}: зорилт биш',
        'Shared surface anomaly {0}: not a target': 'Гадаргын хамтын гажил {0}: зорилт биш',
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
        'Evidence agreeing': 'Тохирч буй нотолгоо', 'IP sections': 'ӨТ огтлолууд', 'IP sections: chargeability': 'ӨТ огтлол: цэнэглэгдэх чадвар', 'IP sections: resistivity': 'ӨТ огтлол: хувийн эсэргүүцэл', 'Soil anomalies': 'Хөрсний гажлууд', 'Mapped veins': 'Зурагласан судал',
        'Strike': 'Суналын чиглэл', '{0}° ({1})': '{0}° ({1}-ээр)',
        'the declared plane': 'тодорхойлсон хавтгай', 'the measured attitudes': 'хэмжсэн уналын элементүүд',
        'the mapped traces': 'зурагласан шугамууд', "the ground's own shape": 'газрын өөрийн хэлбэр',
        'Dug as': 'Ухах арга', '{0} m trench': '{0} m суваг', '{0} m stepped trench': '{0} m шатлалтай суваг', '{0} pits': '{0} шурф',
        '{0} m too steep to dig': '{0} m ухахад хэт эгц', 'shortened {0} m at its ends': 'төгсгөлүүдээс {0} m богиносгосон',
        'Volume to dig': 'Ухах эзлэхүүн', 'Channel samples': 'Ховилын дээж', 'No cost declared': 'Зардал тодорхойлоогүй',
        'Information': 'Мэдээлэл', '{0} ± {1} nats about the competing interpretations': 'өрсөлдөгч тайлбаруудын тухай {0} ± {1} нат',
        'Expected target': 'Хүлээгдэж буй зорилт', '{0} m, P10–P90 {1}–{2} m': '{0} m, P10–P90 нь {1}–{2} m',
        'Share crossing target': 'Зорилтыг огтлох хувь', 'Steepest ground': 'Хамгийн их налуу',
        // Drill logs and details
        'Drillhole log channel': 'Цооногийн өгөгдлийн давхарга', 'Hole status': 'Цооногийн төлөв',
        'No value recorded / gap': 'Утга бүртгэгдээгүй / завсар',
        'recorded descriptions / categories': 'бүртгэгдсэн тодорхойлолт / ангилал', 'Current drill hole': 'Одоогийн өрмийн цооног', 'Historical drill hole': 'Түүхэн өрмийн цооног',
        'Mapped feature': 'Зурагласан объект',
        // What a shell is and the bodies a piece of it holds (the owner's decision of 14 December 2026).
        'Model shell: the model drawn at this level, not an anomaly body; it carries no deposit hypothesis.':
            'Загварын бүрхүүл: загварыг энэ түвшинд зурсан дүрс, гажлын биет биш; ордын таамаглал агуулаагүй.',
        'Holds anomaly body': 'Агуулсан гажлын биет', 'Holds anomaly bodies': 'Агуулсан гажлын биетүүд',
        'barren more likely': 'хүдэржилтгүй чулуулаг илүү магадлалтай',
        'Trace width is a display symbol, not the physical borehole diameter.': 'Цооногийн шугамын өргөн нь зөвхөн тэмдэг бөгөөд цооногийн бодит диаметр биш.',
        'Depth': 'Гүн', 'Easting': 'Зүүн координат', 'Northing': 'Хойд координат', 'Azimuth deg': 'Азимут, град', 'Dip deg': 'Налуу, град',
        'Type': 'Төрөл', 'Source': 'Эх сурвалж',
        'Unknown': 'Тодорхойгүй', 'Click a hole, body or mapped feature to see its details.': 'Дэлгэрэнгүйг харахын тулд цооног, биет эсвэл зурагласан объект дээр дарна уу.',
        'Assays': 'Шинжилгээ', 'No records': 'Бүртгэл алга', 'Samples': 'Дээж', 'Recorded peaks': 'Бүртгэгдсэн оргил утгууд',
        'Element': 'Элемент', 'Peak': 'Оргил утга', 'No results recorded': 'Үр дүн бүртгэгдээгүй', 'Geology log ({0})': 'Геологийн бүртгэл ({0})',
        'Rock and mineralization': 'Чулуулаг ба хүдэржилт', 'No description': 'Тодорхойлолт алга', 'Samples ({0})': 'Дээж ({0})', 'Sample': 'Дээж', 'chem.': 'хим.',
        'Display trajectory': 'Харуулах замнал', 'Position basis': 'Байрлалын үндэслэл', 'Elevation basis': 'Өндрийн үндэслэл',
        'Survey / trajectory source': 'Хэмжилт / замналын эх сурвалж', 'Display north reference': 'Харуулах хойд зүгийн суурь',
        'Evidence role': 'Нотолгооны үүрэг', 'Qualification': 'Үнэлгээ', 'Canonical scientific contract': 'Шинжлэх ухааны үндсэн гэрээ',
        'Source and scientific metadata': 'Эх сурвалж ба шинжлэх ухааны мета өгөгдөл', 'Source and qualification': 'Эх сурвалж ба үнэлгээ',
        // The words the runs record of a layer, a model or a hole that its details write as they
        // are: an evidence role, a decision use, a depth-of-investigation state, a north reference,
        // and the sentences the pipeline writes the same for every hole of a kind.
        'observation': 'ажиглалт', 'derived': 'тооцоолж гаргасан', 'model_prediction': 'загварын таамаг', 'interpretation': 'тайлал',
        'design_assumption': 'төслийн таамаглал', 'plan': 'төлөвлөгөө', 'geological_support': 'геологийн дэмжлэг',
        'optical_context': 'оптик дэвсгэр',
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
        'Dip': 'Налуу',
        'CRS': 'Координатын систем', 'LOCAL metres — CRS unknown': 'ДОТООД метр — координатын систем тодорхойгүй', 'Relative Z (not RL)': 'Харьцангуй Z (өндөр биш)',
        'Relative origin; RL and vertical datum unknown': 'Харьцангуй эхлэл; өндөр ба босоо суурь тодорхойгүй', 'Vertical depth': 'Босоо гүн',
        'Year': 'Он', 'Area': 'Талбай', 'Occurrence': 'Илрэл', 'Line': 'Шугам', 'Station': 'Цэг',
        'Model': 'Загвар', 'Downhole depth': 'Цооногийн дагуух гүн',
        'Drill hole': 'Өрмийн цооног',
        'Proposed': 'Төлөвлөсөн', 'Planned drill hole': 'Төлөвлөсөн өрмийн цооног', 'Collar details': 'Амсрын мэдээлэл',
        'Volume': 'Эзлэхүүн', 'Length': 'Урт', 'Width': 'Өргөн', 'Height': 'Өндөр', 'Top depth': 'Оройн гүн', 'Base depth': 'Ёроолын гүн',
        'Threshold': 'Босго', 'unit unknown': 'нэгж тодорхойгүй', 'Intended physical unit': 'Зорилтот физик нэгж', 'Calibration': 'Тохируулга',
        'Pending: stored value × {0} + {1}; raw values retained': 'Хүлээгдэж буй: хадгалсан утга × {0} + {1}; анхны утгуудыг хадгалсан',
        'Surface': 'Гадарга', 'Display cell': 'Харуулах нүд', 'Surface limits': 'Гадаргын хязгаар', 'Fit': 'Тохирол', 'DOI state': 'Судалгааны гүний төлөв',
        "The model's own cells": 'Загварын өөрийн нүднүүд',
        'Decision use': 'Шийдвэрт ашиглах', 'Decision basis': 'Шийдвэрийн үндэслэл', 'Status': 'Төлөв',
        'Excluded from planning — diagnostic model': 'Төлөвлөлтөөс хассан — оношилгооны загвар', 'Exclusion reason': 'Хассан шалтгаан',
        'DOI coverage': 'Судалгааны гүнд хамрагдсан хувь',
        // How certain a body is, and where a magnetic and a chargeable body coincide
        'How certain each body is': 'Биет бүр хэр тодорхой вэ',
        // Deposit hypotheses: the bodies a run ranked, the deposit models of the catalogue
        // (config/methodology/deposit_models.json) and the deposit maps
        'Deposit hypotheses': 'Ордын таамаглал', 'deposit hypotheses': 'ордын таамаглал',
        'Deposit-hypothesis body': 'Ордын таамаглалын биет', 'Deposit-hypothesis bodies': 'Ордын таамаглалын биетүүд',
        'weight {0}': 'жин {0}', 'no deposit model ranked': 'ордын загвар эрэмбэлэгдээгүй',
        'Outside the detail areas': 'Нарийвчилсан талбайнуудаас гадна',
        "{0} of {1} outside the detail areas, by its leading deposit model's weighted support ratio against barren ground":
            'Нарийвчилсан талбайнуудаас гадна {1}-ээс {0}-р, тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар',
        "{0} of {1} in its area, by its leading deposit model's weighted support ratio against barren ground":
            '{1}-ээс {0}-р, талбайдаа, тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар',
        'Leading deposit model': 'Тэргүүлэх ордын загвар', 'Weighted support ratio against barren ground': 'Хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа',
        // A hole's stretches inside the deposit-hypothesis bodies (scene_deposits.hole_crossings)
        'Inside deposit bodies': 'Ордын биетийн доторх хэсэг', 'Colour': 'Өнгө',
        '{0} of {1} in its area': 'талбайдаа {1}-ээс {0}-р',
        "Hole interval inside a deposit body, in the body's colour": 'Ордын биетийн доторх цооногийн интервал, биетийн өнгөөр',
        "Where a drill hole passes through a deposit-hypothesis body, that stretch of the hole is drawn thicker, in the body's colour with a dark rim, through the body's surface, while the body is shown. A stretch is found as the deposit check finds it: a sample every 2 m down the hole's drawn path is inside the body where it lies in one of the body's own cells (inside its footprint between its top and base where the run recorded no cells), and a stretch runs from the top of its first sample inside to the base of its last. Each hole's details list its stretches with the body's rank, id and leading deposit model.":
            'Өрмийн цооног ордын таамаглалын биетийг дайран гарсан газарт цооногийн тэр хэсгийг биет харагдаж байх үед биетийн өнгөөр, бараан хүрээтэй, илүү бүдүүн, биетийн гадаргуугаар нэвтрүүлэн зурсан. Хэсгийг ордын шалгалтын адилаар олно: цооногийн зурсан замын дагуу 2 m тутамд авсан дээж биетийн өөрийн нүднүүдийн аль нэгэнд (ажиллагаа нүд бүртгээгүй бол биетийн талбай дотор, оройгоос ёроолын хооронд) байвал биет дотор гэж үзэж, хэсэг нь дотор байгаа эхний дээжийн оройгоос сүүлчийн дээжийн ёроол хүртэл үргэлжилнэ. Цооног бүрийн дэлгэрэнгүйд хэсгүүдийг биетийн эрэмбэ, дугаар, тэргүүлэх ордын загвартай нь жагсаасан.',
        'Relative weight': 'Харьцангуй жин', 'Ranked first': 'Нэгдүгээр эрэмбэтэй',
        // A weight said as the share it is (scene_inspection depositEssentials), 14 December 2026; drafts.
        '{0} of the weight among the {1} models scored': 'үнэлсэн {1} загварын нийт жингийн {0}', 'Weights': 'Жингүүд',
        "Each relative weight rests on the models' assumed starting weights (the licence's priors) as well as on the catalogue's drafted likelihoods; it is not a calibrated chance that a deposit exists.":
            'Харьцангуй жин бүр загваруудын таамагласан эхлэлийн жин (тусгай зөвшөөрлийн априори магадлал) болон каталогийн төсөл үнэний хувь бүхий функцуудад тулгуурладаг; энэ нь орд байх магадлалыг шалгаж тохируулсан утга биш.',
        // How a deposit-hypothesis body glows, by its band of evidence
        'Evidence (Kass and Raftery, 1995)': 'Нотолгоо (Касс ба Рафтери, 1995)',
        "barren ground ranked first": "хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй",
        "barren ground first, weight {0}": "хүдэржилтгүй чулуулаг нэгдүгээрт, жин {0}",
        "Deposit type (colour)": "Ордын төрөл (өнгө)",
        "Evidence (white glow)": "Нотолгоо (цагаан гэрэлтэлт)",
        "below {0}: no glow": "{0}-аас бага: гэрэлтэхгүй",
        "The white glow is the band of the leading deposit model's weighted support ratio against barren ground (Kass and Raftery's 1995 categories for a Bayes factor, a convention here), whatever the colour.": "Цагаан гэрэлтэлт нь өнгөнөөс үл хамааран тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцааны зэрэглэл юм (Касс ба Рафтерийн (1995) Байесийн факторт өгсөн ангиллыг энд тохиролцоо болгон хэрэглэнэ).",
        "Barren ground ranked first": "Хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй",
        // How a deposit body is drawn, in its details: solid whether it glows or not (the owner's
        // request of 9 December 2026), drafts.
        "Solid, as every deposit body is.": "Ордын бүх биетийн адил цул.",
        "In its leading deposit model's colour.": "Тэргүүлэх ордын загварынх нь өнгөөр.",
        "Filled in its leading deposit model's colour, the dot on its label's, while Colour bodies by deposit model, under Display, is on, as it is when the page opens, and otherwise in the colour of what was measured, {0}.": "Харагдац хэсгийн «Биетүүдийг ордын загвараар будах» асаалттай үед (хуудас нээгдэхэд асаалттай байдаг) шошгон дээрх цэгийн адил тэргүүлэх ордын загварынх нь өнгөөр, бусад үед юу хэмжсэний өнгөөр ({0}) будна.",
        "Its run ranks barren ground above every deposit model, so barren ground is the likelier, which its label says; it glows by its support ratio all the same.": "Ажиллагаа нь хүдэржилтгүй чулуулгийг ордын бүх загвараас дээгүүр эрэмбэлсэн тул хүдэржилтгүй чулуулаг нь илүү магадлалтай бөгөөд үүнийг шошго нь заана; гэсэн ч дэмжлэгийн харьцаагаараа гэрэлтэнэ.",
        "Barren ground ranked first, drawn as the rest: {0}, {1} of them glowing": "Хүдэржилтгүй чулуулаг нэгдүгээр эрэмбэтэй, бусдын адил зурсан: {0}, үүнээс {1} нь гэрэлтэнэ",
        "Each labelled with its rank in its area, its leading deposit model, and that model's weighted support ratio against barren ground (SR) with its band of evidence, and with its name too where bodies of equal evidence share a rank and model; the models' weights, and whether the run ranks barren ground first, are in each body's details. Every body is labelled, whatever its support ratio; with Label every anomaly body, under Display, off, one too weak to glow is labelled only while the pointer is over it or its details are open. Drawn solid whether they glow or not; the shells of their inversions open hidden, a tick away.": "Тус бүрийг талбай дахь эрэмбэ, тэргүүлэх ордын загвар, тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа (SR), нотолгооны зэрэглэлээр нь, ижил нотолгоотой биетүүд нэг эрэмбэ, нэг загвартай бол мөн нэрээр нь нэрлэсэн; загваруудын жин, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн эсэхийг биет бүрийн дэлгэрэнгүй өгнө. Биет бүрийг дэмжлэгийн харьцаанаас үл хамааран шошголно; Харагдац хэсгийн «Гажлын биет бүрийг шошголох»-ыг унтраасан үед гэрэлтэхгүй биетийг заагч дээр нь байх эсвэл дэлгэрэнгүй нь нээлттэй үед л шошголно. Гэрэлтдэг эсэхээс үл хамааран цул; тэдгээрийн урвуу бодлогын бүрхүүлүүд нуугдсан байдлаар нээгдэх бөгөөд нэг товшилтоор харагдана.",
        // A deposit body filled in its measured quantity's colour, its deposit model on its label's
        // dot (the owner's choice of 7 December 2026); drafts.
        'Colour bodies by deposit model': 'Биетүүдийг ордын загвараар будах',
        'Label every anomaly body': 'Гажлын биет бүрийг шошголох',
        // Every body drawn as its surface between the cell centres, or as its cells while the
        // reader asks for blocks (the owner's decision of 10 December 2026); drafts.
        'Show bodies as blocks': 'Биетүүдийг блокоор харуулах',
        'raw, true cells': 'түүхий, бодит нүднүүд',
        "On: every shell and body is drawn as its model's cells as inverted, each cell whose value reaches its level a whole block. Off: as the surface where its model's values cross its level between the cell centres, nothing smoothed.": 'Асаасан үед: бүрхүүл ба биет бүрийг загварынх нь урвуу бодлогын гаргасан нүднүүдээр, утга нь түвшинд хүрсэн нүд бүрийг бүтэн блокоор зурна. Унтраасан үед: загварынх нь утгууд нүдний төвүүдийн хооронд түвшинг нь давах гадаргуугаар, юу ч тэгшитгээгүй зурна.',
        "Presentation only: each shell and body is drawn as the surface where its model's values cross its level, the values taken to change in a straight line between the centres of neighbouring cells. Nothing is smoothed, so the surface holds exactly the centres of the cells that reach the level, each piece of them a surface of its own, and each triangle is lit flat by its own normal. Show bodies as blocks, under Display, draws the model's cells as inverted instead, each cell that reaches the level a whole block; the volumes, depths and dimensions are counted on those cells either way.": 'Зөвхөн дүрслэл: бүрхүүл ба биет бүрийг загварынх нь утгууд түвшинг нь давах гадаргуугаар зурсан бөгөөд утгыг хөрш нүднүүдийн төвүүдийн хооронд шулуунаар өөрчлөгдөнө гэж авсан. Юу ч тэгшитгээгүй тул гадаргуу нь түвшинд хүрсэн нүднүүдийн төвүүдийг яг агуулах бөгөөд тэдгээрийн хэсэг бүр тусдаа гадаргуу, гурвалжин бүрийг өөрийн нормалаар хавтгай гэрэлтүүлнэ. Харагдац хэсгийн «Биетүүдийг блокоор харуулах» нь оронд нь загварын урвуу бодлогын гаргасан нүднүүдийг, түвшинд хүрсэн нүд бүрийг бүтэн блокоор зурна; эзлэхүүн, гүн ба хэмжээсийг аль ч тохиолдолд эдгээр нүднүүдээр тоолно.',
        "The surface where its model crosses its level between the centres of its cells of {0} m; nothing smoothed": 'Загварынх нь {0} m-ийн нүднүүдийн төвүүдийн хооронд түвшинг нь давах гадаргуу; юу ч тэгшитгээгүй',
        "Off when the page opens: a body too weak to glow is named only while the pointer is over it or its details are open. On: every deposit-hypothesis body is named, whatever its support ratio.": "Хуудас нээгдэхэд унтраалттай: гэрэлтэхгүй биетийг заагч дээр нь байх эсвэл дэлгэрэнгүй нь нээлттэй үед л нэрлэнэ. Асаасан үед: ордын таамаглалын биет бүрийг дэмжлэгийн харьцаанаас үл хамааран нэрлэнэ.",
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
        'a support ratio below {0}, not worth more than a bare mention: no glow': '{0}-аас бага дэмжлэгийн харьцаа, дурдахаас цаашгүй: гэрэлтэхгүй',
        'positive, a support ratio of {1} to {2}: faint glow': 'эерэг, дэмжлэгийн харьцаа {1}-аас {2}: бүдэг гэрэлтэлт',
        'strong, a support ratio of {2} to {3}: bright glow': 'хүчтэй, дэмжлэгийн харьцаа {2}-оос {3}: тод гэрэлтэлт',
        'very strong, a support ratio of {3} or more: brightest glow': 'маш хүчтэй, дэмжлэгийн харьцаа {3} ба түүнээс их: хамгийн тод гэрэлтэлт',
        // The note of a page written before 14 December 2026, when a body and its shell both opened
        // shown, which the views recorded in config/deliverables of 12 December 2026 carry, for such
        // a page drawn by this viewer (view_frames.with_viewer).
        "Deposit-hypothesis bodies are the bodies a deposit-hypotheses run ranked: each the body inventory's base body of a magnetic model or a joint 3-D IP chargeability fit (its interpretable cells at or above the model's 90th percentile, or the model's floor where that is higher), found in the same model of this view's runs and drawn only where it holds the footprint and depths the run recorded, drawn as every body is: the surface where its model's value crosses the body's level between the cell centres, nothing smoothed, or its cells while Show bodies as blocks, under Display, is on. Each is labelled with its rank in its area, its leading deposit model, that model's weighted support ratio against barren ground (SR) and the band of its evidence (very strong, strong, positive or weak, the bands of the glow below), and where bodies of equal evidence share a rank and model, so that two labels would read the same, with its name too, as the list and its details name it; the models' weights, and whether its run ranks barren ground first with barren ground's weight, are in its details. In each area the bodies are ranked by their leading deposit model's weighted support ratio against barren ground, highest first, equal ratios sharing a rank; the bodies the run assigned to no area are ranked among themselves. Every body is shown when the page opens, solid whether it glows or not. Its colour can say what was measured: each is filled in the colour of the quantity of the model it was found in, chargeability yellow and magnetic susceptibility or magnetisation red (resistivity or conductivity green), one colour for each quantity and not by value. Its deposit type is the dot on its label, in its leading deposit model's colour, which the legend and the layer tree give too; Colour bodies by deposit model, under Display, fills the bodies in their models' colours instead, and is on when the page opens. Its white glow says how strong the evidence is, by that model's weighted support ratio against barren ground: no glow below 3, a faint glow from 3 to 20 (positive evidence in the categories Kass and Raftery, 1995, give for a Bayes factor, a convention here since this ratio is not one), a bright glow from 20 to 150 (strong) and the brightest above 150 (very strong). A body the run ranks barren ground first for, barren ground likelier than every deposit model, is drawn as the rest are and glows by the same rule; its details say barren ground is first. A body that glows is labelled always, and one too weak to glow only while the pointer rests on it, while its details are open or while Label everything, under Display, is on; where the labels crowd, the label of a body whose run ranks barren ground first gives way to the others, and the card the pointer shows over a body names it. The glow is presentation only: its white lies on the body and in a halo about fifteen pixels wide around it on the screen, and is no part of the data. A support ratio says how many times likelier the body's evidence is under the model than under a barren rock unit, by the catalogue's drafted likelihoods alone; a relative weight is conditional on those likelihoods and the licence's priors. Neither is the probability that a deposit exists. Lowering the opacity of bodies and shells, under Display, draws them see-through, still glowing. A body is a piece of a shell of the inversion it was found in, so the two occupy the same cells: both are shown when the page opens, the body drawn over its shell.": "Ордын таамаглалын биетүүд нь ордын таамаглалын ажиллагааны эрэмбэлсэн биетүүд: тус бүр нь соронзон загвар эсвэл хамтарсан 3D ӨТ-ийн цэнэглэгдэх чадварын тохирлын биетийн бүртгэлийн үндсэн биет (загварын 90-р перцентиль, эсвэл түүнээс өндөр бол загварын доод хязгаараас дээш тайлбарлах боломжтой нүднүүд) бөгөөд энэ харагдацын ажиллагаануудын мөн тэр загвараас олж, ажиллагааны бүртгэсэн ул мөр ба гүнтэй таарсан тохиолдолд л зурж, бусад биетийн адил зурсан: загварынх нь утга биетийн түвшинг нүдний төвүүдийн хооронд давах гадаргуугаар, юу ч тэгшитгээгүй, эсвэл Харагдац хэсгийн «Биетүүдийг блокоор харуулах» асаалттай үед нүднүүдээр нь. Тус бүрийг талбай дахь эрэмбэ, тэргүүлэх ордын загвар, тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа (SR), нотолгооны зэрэглэлээр нь (доорх гэрэлтэлтийн зэрэглэлүүд: маш хүчтэй, хүчтэй, эерэг эсвэл сул) нэрлэсэн бөгөөд ижил нотолгоотой биетүүд нэг эрэмбэ, нэг загвартай тул хоёр шошго адилхан уншигдах бол жагсаалт болон дэлгэрэнгүйд нэрлэдгээр нь мөн нэрээр нь нэрлэнэ; загваруудын жин, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн эсэх, хүдэржилтгүй чулуулгийн жинг дэлгэрэнгүй нь өгнө. Талбай бүрт биетүүдийг тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар нь ихээс бага руу эрэмбэлж, ижил харьцаатай биетүүд нэг эрэмбэ хуваалцана; ажиллагаа аль ч талбайд хамааруулаагүй биетүүдийг хооронд нь эрэмбэлнэ. Хуудас нээгдэхэд бүх биет гэрэлтдэг эсэхээс үл хамааран цул харагдана. Өнгө нь юу хэмжсэнийг заах боломжтой: биет бүрийг олдсон загварынх нь хэмжигдэхүүний өнгөөр будна, цэнэглэгдэх чадварыг шараар, соронзон мэдрэмж эсвэл соронзлолыг улаанаар (хувийн цахилгаан эсэргүүцэл эсвэл цахилгаан дамжуулах чанарыг ногооноор), хэмжигдэхүүн бүрт нэг өнгө, утгаар нь биш. Ордын төрөл нь шошгон дээрх тэргүүлэх ордын загварынх нь өнгөтэй цэг бөгөөд тэмдэглэгээ ба давхаргын мод мөн үүнийг өгнө; Харагдац хэсгийн «Биетүүдийг ордын загвараар будах» нь биетүүдийг оронд нь загваруудынх нь өнгөөр будах бөгөөд хуудас нээгдэхэд асаалттай байна. Цагаан гэрэлтэлт нь нотолгоо хэр хүчтэйг тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар заана: 3-аас доош гэрэлтэхгүй, 3-аас 20 бүдэг гэрэлтэлт (Касс ба Рафтерийн (1995) Байесийн факторт өгсөн ангиллаар эерэг нотолгоо; харьцаа нь Байесийн фактор биш тул энд тохиролцоо болгон хэрэглэнэ), 20-оос 150 тод гэрэлтэлт (хүчтэй), 150-аас дээш хамгийн тод (маш хүчтэй). Ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн, өөрөөр хэлбэл хүдэржилтгүй чулуулаг ордын бүх загвараас илүү магадлалтай биетийг бусдын адил зурж, мөн дүрмээр гэрэлтүүлнэ; хүдэржилтгүй чулуулаг нэгдүгээрт гэдгийг дэлгэрэнгүй нь заана. Гэрэлтдэг биетийг үргэлж, гэрэлтэхгүй биетийг зөвхөн заагч дээр нь байх, дэлгэрэнгүй нь нээлттэй байх эсвэл Харагдац хэсгийн «Бүгдийг шошголох» асаалттай үед шошголно; шошгууд бөөгнөрсөн газарт ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн биетийн шошго бусдад байраа тавьж өгөх бөгөөд заагчийг биет дээр байлгахад гарах карт түүнийг нэрлэнэ. Гэрэлтэлт нь зөвхөн дүрслэл: түүний цагаан өнгө биет дээр болон дэлгэц дээр биетийг тойрсон арван тав орчим пикселийн өргөнтэй гэрэлт хүрээнд байх бөгөөд өгөгдлийн хэсэг биш. дэмжлэгийн харьцаа нь биетийн нотолгоо хүдэржилтгүй чулуулгийн нэгжээс тухайн загварын дор хэд дахин илүү магадлалтайг зөвхөн каталогийн төсөл үнэний хувь бүхий функцуудаар хэлнэ; харьцангуй жин нь эдгээр функц ба тусгай зөвшөөрлийн априори магадлалаас хамаарна. Аль нь ч орд байх магадлал биш. Харагдац хэсгийн «Биет ба бүрхүүлийн тод байдал»-ыг багасгавал тэдгээрийг гэрэлтэлтийг нь хэвээр нэвт харагдахаар зурна. Биет нь олдсон урвуу бодлогынхоо бүрхүүлийн нэг хэсэг тул хоёулаа нэг нүднүүдийг эзэлнэ: хуудас нээгдэхэд хоёулаа харагдах бөгөөд биетийг бүрхүүлийнх нь дээр зурна.",
        'Deposit models': 'Ордын загварууд', 'reference (1)': 'жишиг (1)', 'Drawn from': 'Эх биет',
        // A deposit-hypothesis body's size and depth (scene_inspection.ts depositSize).
        'Size and depth': 'Хэмжээ ба гүн', 'Mean vertical thickness': 'Дундаж босоо зузаан',
        'Plan length': 'Дээрээс харсан урт', 'Plan width': 'Дээрээс харсан өргөн', 'Long-axis bearing': 'Урт тэнхлэгийн чиглэл',
        'None: nearly round in plan': 'Байхгүй: дээрээс харахад бараг дугуй', 'Reading': 'Тайлбар',
        "The size of a geophysical anomaly on the model's cells, not of an orebody; no tonnage is given.":
            'Загварын нүдэн дээрх геофизикийн гажлын хэмжээ бөгөөд хүдрийн биетийнх биш; тоннаж өгөхгүй.',
        'Deposit-hypotheses run': 'Ордын таамаглалын ажиллагаа', 'Target': 'Зорилт',
        // A feature's details: its essentials, the rest behind More (scene_inspection.ts), and a
        // deposit-hypothesis body's essentials (depositEssentials), 3 December 2026; drafts.
        'More': 'Бусад мэдээлэл', 'How it is drawn': 'Хэрхэн зурсан', 'Model and fit': 'Загвар ба тохирол',
        'Barren ground': 'Хүдэржилтгүй чулуулаг', '{0}, ranked first': '{0}, нэгдүгээр эрэмбэтэй', 'Evidence': 'Нотолгоо',
        'support ratio {0} ({1})': 'дэмжлэгийн харьцаа {0} ({1})',
        'weak': 'сул', 'positive': 'эерэг', 'strong': 'хүчтэй', 'very strong': 'маш хүчтэй',
        'no glow': 'гэрэлтэхгүй', 'faint glow': 'бүдэг гэрэлтэлт', 'bright glow': 'тод гэрэлтэлт', 'brightest glow': 'хамгийн тод гэрэлтэлт',
        '{0} of {1} in {2}': '{2} талбайд {1}-ээс {0}-р', '{0} of {1} outside the detail areas': 'Нарийвчилсан талбайнуудаас гадна {1}-ээс {0}-р',
        'ranked in {0}': '{0} талбайд эрэмбэлэгдсэн', 'ranked outside the detail areas': 'нарийвчилсан талбайнуудаас гадна эрэмбэлэгдсэн',
        '#{0} outside the areas': '#{0} талбайнуудаас гадна',
        'Depth below ground': 'Газраас доошх гүн', 'Size': 'Хэмжээ', '{0}–{1} m, top to base': '{0}–{1} m, оройгоос ёроол хүртэл',
        '{0} m, mean vertical': '{0} m, дундаж босоо',
        // A piece of a shell's drawn solid, picked (scene_inspection bodyDetails).
        'Piece {0} of {1}': 'Тусдаа хэсэг {0} ({1}-ээс)', 'Measured on': 'Хэмжилтийн суурь',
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
        'relative weight': 'харьцангуй жин',
        // Focus on a body.
        'Focus': 'Төвлөрөх', 'Leave focus': 'Төвлөрлөөс гарах',
        "Depth-to-top droppers, under Display and off when the page opens, are drawn from every shell, deposit body and coincidence volume shown: from the middle of the top face of its cell that lies least far below the ground up to the ground, labelled with its depth to top counted on its cells, a deposit body's after its name; a body whose top is at the ground has none. With Label every anomaly body off, a deposit body too weak to glow is labelled only while the pointer is over it or its details are open.":
            "Харагдац хэсгийн «Оройн гүний шугам» (хуудас нээгдэхэд унтраалттай) нь харагдаж буй бүрхүүл, ордын биет, давхцлын эзлэхүүн бүрээс зурагдана: газраас хамгийн бага гүнд орших нүднийх нь оройн талын голоос газар хүртэл, нүднүүд дээр нь тоолсон оройн гүнээр шошголно, ордын биетийнхийг нэрийнх нь ард бичнэ; орой нь газрын гадарга дээр байгаа биетэд шугам зурахгүй. «Гажлын биет бүрийг шошголох»-ыг унтраасан үед гэрэлтэхгүй сул ордын биетийг зөвхөн заагч дээр нь байх эсвэл дэлгэрэнгүй нь нээлттэй үед шошголно.",
        'Isolate': 'Тусгаарлах', 'Show all': 'Бүгдийг харуулах', 'Isolated: {0}': 'Тусгаарласан: {0}',
        'Overview map': 'Тойм зураг',
        'Click a place to look at it': 'Газар дээр дарж тийш харах',
        'Presentation only: the overview map, a panel the bar along the left edge opens, shows the licence, its sub-areas and IP lines in plan, north up, at one scale east and north, with the camera, the ground it sees and the point it looks at; a click on it moves that point there.':
            'Зөвхөн дүрслэл: зүүн захын товчлууруудын баганаас нээгддэг тойм зураг нь тусгай зөвшөөрөл, түүний участикууд ба ӨТ шугамуудыг хойд зүг дээш, зүүн ба хойд чиглэлд нэг масштабтайгаар, камер, түүний харж буй газар болон харах цэгийн хамт харуулна; зураг дээр дарахад харах цэгийг тэнд шилжүүлнэ.',
        'The other shells and surfaces are drawn as faint ghosts and cannot be picked.': 'Бусад бүрхүүл, гадаргууг бүдэг сүүдэр мэт зурсан бөгөөд сонгох боломжгүй.',
        "Presentation only: Isolate, in a shell's or a geological surface's details or by right-clicking or long-pressing a shell, draws every other shell and surface as a faint ghost, each surface at 12 % opacity (a closed shell seen through both its sides about 23 %), which cannot be picked; sections, holes and labels stay as they are. Show all or Esc ends it.": 'Зөвхөн дүрслэл: бүрхүүл эсвэл геологийн гадаргуугийн дэлгэрэнгүйд, эсвэл бүрхүүл дээр баруун товч дарах буюу удаан дарж «Тусгаарлах»-ыг сонговол бусад бүх бүрхүүл, гадаргууг бүдэг сүүдэр мэт зурна: гадаргуу бүр 12 %-ийн тод байдалтай (битүү бүрхүүлийн хоёр талыг нэвт харахад ойролцоогоор 23 %), тэдгээрийг сонгох боломжгүй; огтлол, цооног, шошго хэвээр үлдэнэ. «Бүгдийг харуулах» эсвэл Esc үүнийг дуусгана.',
        "Presentation only: bodies, shells and geological surfaces are lit by a key light from the viewer's upper right, a lighter sky above and a darker ground below, added in linear colour; a face lit head-on shows its legend colour, within 1.4 CIEDE2000. Sections, samples and holes are drawn unlit in their legends' colours.": 'Зөвхөн дүрслэл: биет, бүрхүүл, геологийн гадаргууг харагчийн баруун дээд талаас тусах гол гэрэл, дээрээс цайвар тэнгэр, доороос бараан газрын гэрлээр шугаман өнгөөр нэмж гэрэлтүүлнэ; гэрэлд шууд харсан гадаргуу тэмдэглэгээний өнгөө CIEDE2000-аар 1.4-өөс ихгүй зөрүүтэй харуулна. Огтлол, дээж, цооногийг гэрэлтүүлэлгүйгээр тэмдэглэгээний өнгөөр нь зурна.',
        "Presentation only: the corners of the shells, sections and sample markers are stored in steps of at most 5 cm within each one's box, so none is drawn more than 2.5 cm from where it was computed; the models' cells and the runs' records stay the data.":
            'Зөвхөн дүрслэл: бүрхүүл, огтлол, дээжийн тэмдэгтийн оройн цэгүүдийг тус бүрийн хүрээн дотор 5 см-ээс ихгүй алхмаар хадгалдаг тул аль нь ч тооцоолсон байрлалаасаа 2.5 см-ээс илүү зөрж зурагдахгүй; загварын нүднүүд болон ажлын бүртгэлүүд өгөгдөл хэвээр байна.',
        // Labels, the ground and the shells' pieces as the scene draws them.
        "Presentation only: the labels give way to one another so that none covers another: the sub-areas' names first, then the deposit bodies', the lines' and every other feature's, the coordinates last, each moved beside what it names where its own place is taken, and left out where there is no room until the camera gives it some. Every deposit body's name is always written: where no clear place is left it is written over the labels there, but not under a panel, where it could not be read. The name of a body whose run ranks barren ground first takes its place after the others'. A line's or a feature's name shows once it is drawn wide enough on the screen to carry it. A deposit body's label gives its rank, its leading deposit model's short name, that model's weighted support ratio against barren ground (SR) and its band of evidence; the weights of that model and of barren ground, and whether its run ranks barren ground first, are on the card the pointer shows over the body and in its details, and its full name and what its model and band mean are on the label's hover.": "Зөвхөн дүрслэл: шошгууд бие биенээ дарахгүйн тулд ээлжилнэ: эхлээд участикуудын нэр, дараа нь ордын таамаглалын биетийн, шугамын болон бусад объектын нэр, хамгийн сүүлд координат; өөрийн байр нь эзлэгдсэн бол нэрлэж буй зүйлийнхээ хажууд шилжиж, зай байхгүй бол камер зай гаргах хүртэл харагдахгүй. Ордын таамаглалын биет бүрийн нэр үргэлж бичигдэнэ: чөлөөтэй байр үлдээгүй бол тэнд байгаа шошгын дээгүүр бичигдэнэ, харин самбарын доор уншигдахгүй тул бичигдэхгүй. Ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн биетийн нэр бусдынхаас хойно байраа эзэлнэ. Шугам эсвэл объектын нэр нь тухайн зүйл дэлгэц дээр нэрээ багтаахуйц өргөн зурагдсан үед гарна. Ордын таамаглалын биетийн шошго нь түүний эрэмбэ, тэргүүлэх ордын загварын товч нэр, тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа (SR), нотолгооны зэрэглэлийг заана; тэр загвар ба хүдэржилтгүй чулуулгийн жин, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн эсэх нь биет дээр заагчийг барихад гарах карт болон биетийн дэлгэрэнгүйд, биетийн бүтэн нэр, түүний загвар ба зэрэглэлийн утга нь шошгон дээр заагчийг барихад харагдана.",
        'Presentation only: the ground is the terrain, drawn in grey and lit from the north-west as a hillshade is. The ground opacity, under Display, fades the whole ground alike: at 100 % the ground is opaque where nothing else is drawn on the same line of sight, lower down it is drawn see-through at that opacity, and at 0 it is not drawn at all, so whatever lies beneath it shows whole. Over the shells, sections, surfaces and holes beneath or above it the ground is drawn at {0} % of the ground opacity, so they show through it even at 100 %.': 'Зөвхөн дүрслэл: газар нь газрын гадарга бөгөөд түүнийг баруун хойд зүгээс гэрэлтүүлсэн рельефийн сүүдэр мэт саарал өнгөөр зурна. Харагдац хэсгийн Газрын тод байдал нь газрыг бүхэлд нь адилхан бүдгэрүүлнэ: 100 %-д харах шугам дээр өөр юу ч зурагдаагүй газарт газар тунгалаг бус, бууруулах тусам тэр тод байдлаараа нэвт харагдахаар зурагдаж, 0-д огт зурагдахгүй тул доор нь байгаа бүхэн бүтнээрээ харагдана. Газрын доор эсвэл дээр байгаа бүрхүүл, огтлол, гадарга, цооног дээр газрыг газрын тод байдлын {0} %-иар зурдаг тул тэдгээр нь 100 %-д ч нэвт харагдана.',
        "Presentation only: far off, the sample markers grow about their ground points until the smallest is {0} pixels across, those above a population's fence growing as much and staying the larger, so that a licence-wide view shows every sample; close up each is drawn at its own size.":
            "Зөвхөн дүрслэл: алсаас харахад дээжийн тэмдэгтүүд газар дээрх цэгээ тойрон томорч, хамгийн жижиг нь {0} пиксел өргөн болно; түүврийн гажлын босгоос дээш тэмдэгтүүд мөн адил томорч томоороо үлдэнэ, ингэснээр тусгай зөвшөөрлийн хэмжээний харагдацад дээж бүр харагдана; ойроос харахад тэмдэгт бүрийг өөрийн хэмжээгээр зурна.",
        'How certain the body is': 'Биет хэр тодорхой вэ',
        'certain core, every member': 'тодорхой цөм, бүх гишүүн', 'widest extent, any member': 'хамгийн өргөн хүрээ, аль нэг гишүүн',
        'Ensemble members': 'Ансамблийн гишүүд', 'Held by every member': 'Бүх гишүүнд байгаа', 'Certainty': 'Тодорхой байдал',
        'All {0} ensemble inversions agree on {1} of its volume': 'Ансамблийн бүх {0} урвуу бодлого эзлэхүүнийх нь {1}-д санал нийлнэ', "{0} of the body's volume": 'биетийн эзлэхүүний {0}',
        'Members agreeing, on average': 'Санал нийлсэн гишүүд, дунджаар', 'Body volume': 'Биетийн эзлэхүүн',
        'Certain core volume': 'Тодорхой цөмийн эзлэхүүн', 'Widest extent volume': 'Хамгийн өргөн хүрээний эзлэхүүн', 'Counted on': 'Тоолсон нүднүүд',
        'Drawn': 'Зурсан', 'Drawn within': 'Зурсан хүрээ',
        '{0} of {1}': '{1}-ээс {0}', '{0}: no shell at this level': '{0}: энэ түвшинд бүрхүүлгүй',
        'Zoom to the layer': 'Давхарга руу ойртуулах', 'Show details': 'Дэлгэрэнгүйг харуулах', 'Opacity': 'Тод байдал',
        'Filter layers': 'Давхарга шүүх', 'No layer matches': 'Тохирох давхарга алга', 'Try another name, in English or in Mongolian.': 'Өөр нэрээр, англи эсвэл монголоор хайна уу.',
        'Very strong evidence': 'Нотолгоо маш хүчтэй', 'Strong evidence': 'Нотолгоо хүчтэй', 'Positive evidence': 'Нотолгоо эерэг', 'Weak evidence': 'Нотолгоо сул',
        "A licence-wide model: drawn wherever it was inverted except in the ground the view's area models cover, which show that ground at their own detail, so the two are never drawn over each other (the owner's decision of 4 December 2026).": "Тусгай зөвшөөрлийн хэмжээний загвар: урвуу бодлого хийсэн бүх газарт зурагдах боловч харагдацын талбайн загваруудын хамарсан газарт зурагдахгүй, тэр газрыг талбайн загварууд өөрсдийн нарийвчлалаар харуулдаг тул хоёулаа хэзээ ч бие биенийхээ дээр зурагдахгүй (эзэмшигчийн 2026 оны 12-р сарын 4-ний шийдвэр).",
        'The ground every member of the ensemble puts at or above the level': 'Ансамблийн бүх гишүүн түвшинд буюу түүнээс дээш гэж үзсэн газар',
        'The ground any member of the ensemble puts at or above the level': 'Ансамблийн аль нэг гишүүн түвшинд буюу түүнээс дээш гэж үзсэн газар',
        "The shell": "Биет өөрөө", "Its certain core: every member draws it": "Тодорхой цөм: ансамблийн бүх гишүүн үүнийг зурна",
        "Its widest extent: any member draws it": "Хамгийн өргөн хүрээ: аль нэг гишүүн үүнийг зурна",
        'Magnetic and chargeable coincidence': 'Соронзон ба цэнэглэгдэх биетийн давхцал',
        'magnetic and chargeable coincidence': 'соронзон ба цэнэглэгдэх биетийн давхцал', 'Coincidence {0}': 'Давхцал {0}',
        'Share of the magnetic body': 'Соронзон биетээс эзлэх хувь', 'Share of the chargeable body': 'Цэнэглэгдэх биетээс эзлэх хувь',
        'Share inside both depths of investigation': 'Хоёр загварын судалгааны гүнд орох хувь', 'Pieces': 'Хэсгийн тоо', 'Cells': 'Нүд',
        '{0} cells of {1} m': '{1} m-ийн {0} нүд', 'Body': 'Биет', 'Inversion': 'Урвуу бодлого', 'Level': 'Түвшин', 'Level basis': 'Түвшний үндэслэл',
        'Magnetic body': 'Соронзон биет', 'Chargeable body': 'Цэнэглэгдэх биет',
        'the 90th percentile of the interpretable model, or its floor where higher (set by the percentile)':
            'тайлбарлах боломжтой загварын 90-р перцентиль, эсвэл түүнээс өндөр бол доод хязгаар (перцентилээр тогтоосон)',
        'the 90th percentile of the interpretable model, or its floor where higher (set by the floor)':
            'тайлбарлах боломжтой загварын 90-р перцентиль, эсвэл түүнээс өндөр бол доод хязгаар (доод хязгаараар тогтоосон)',
        'the chargeable threshold the run recorded for the fit': 'ажиллагааны тухайн тохиролд бүртгэсэн цэнэглэгдэлтийн босго',
        'Magnetic and chargeable coincidence volumes (sky blue) are the 25 m cells of the body inventory\'s lattice that a magnetic body and a chargeable body both hold. A magnetic body is the body inventory\'s: the susceptibility model inside its judged depth of investigation, its sensitivity above the model\'s 25th percentile, cut at the 90th percentile of that ground or at the model\'s floor (the lowest fixed level its run was given, 0.01 SI) where that is higher, the level the drill calculation reads. A chargeable body is the joint 3-D IP model\'s chargeability at or above the chargeable threshold its run recorded, inside the same kind of ground. Pieces of fewer than 8 cells are left out. Each is drawn as every body is: the surface where the smaller of the two models\' values, each over its own body\'s level, crosses 1 between the cell centres, nothing smoothed, or its cells while Show bodies as blocks, under Display, is on. They open shown and take the opacity of bodies and shells, under Display, as every body does.':
            'Соронзон ба цэнэглэгдэх биетийн давхцлын эзлэхүүнүүд (цэнхэр) нь биетийн бүртгэлийн торын 25 m нүднүүдээс соронзон биет ба цэнэглэгдэх биет хоёулаа эзэлсэн нүднүүд юм. Соронзон биет нь биетийн бүртгэлийнх: соронзон мэдрэмжийн загварыг үнэлсэн судалгааны гүн дотор, мэдрэмж нь загварын 25-р перцентилээс дээш газарт авч, тэр газрын 90-р перцентилээр, эсвэл загварын доод хязгаар (ажиллагаанд өгсөн хамгийн бага тогтмол түвшин, 0.01 SI) түүнээс өндөр бол түүгээр огтолсон бөгөөд өрөмдлөгийн тооцоо энэ түвшинг уншдаг. Цэнэглэгдэх биет нь хамтарсан 3D ӨТ загварын цэнэглэгдэх чадвар ажиллагааны бүртгэсэн цэнэглэгдэлтийн босгоос дээш байгаа ижил төрлийн газар юм. 8-аас цөөн нүдтэй хэсгийг орхисон. Тус бүрийг бусад биетийн адил зурсан: хоёр загварын утгыг тус бүрийг өөрийн биетийн түвшинд хуваасны бага нь нүдний төвүүдийн хооронд 1-ийг давах гадаргуугаар, юу ч тэгшитгээгүй, эсвэл Харагдац хэсгийн «Биетүүдийг блокоор харуулах» асаалттай үед нүднүүдээр нь. Тэдгээр нь харагдах байдлаар нээгдэх ба бусад биетийн адил Харагдац хэсгийн «Биет ба бүрхүүлийн тод байдал»-ыг дагана.',
        'No magnetic model of the view covers the ground of a joint 3-D IP model, so no coincidence is drawn.':
            'Харагдацын аль ч соронзон загвар хамтарсан 3D ӨТ загварын газрыг хамардаггүй тул давхцал зураагүй.',
        'Model body': 'Загварын биет', 'Below detection': 'Илрүүлэх хязгаараас доош', 'Class': 'Ангилал',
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
        'Dug trenches': 'Ухсан суваг', 'Dug trench': 'Ухсан суваг', 'Lithology': 'Чулуулгийн төрөл',
        'Alteration': 'Хувирал', 'Mineralisation': 'Хүдэржилт', 'Vein': 'Судал', 'Structure': 'Бүтэц',
        'Left wall': 'Зүүн хана', 'Right wall': 'Баруун хана', 'Both walls': 'Хоёр хана',
        'Bedding': 'Үелэл', 'Foliation': 'Сланцлаг', 'Fault': 'Хагарал', 'Joint': 'Ан цав',
        'Dyke': 'Дайк', 'Contact': 'Хил', 'Undifferentiated': 'Ялгаагүй',
        'Georeference': 'Газарзүйн байршуулалт', 'Position uncertainty': 'Байршлын тодорхойгүй байдал',
        'Planes drawn': 'Зурсан хавтгай', 'Layout': 'Файлын бүтэц', 'Record': 'Бичлэг',
        'Chainage': 'Сувгийн дагуух зай', 'Chainage drawn': 'Зурсан хэсгийн зай', 'Code': 'Код', 'Name': 'Нэр', 'Intensity': 'Эрчим',
        'Dip direction/dip': 'Уналын азимут/өнцөг', 'Wall': 'Хана', 'Description': 'Тайлбар',
        'Georeference checks': 'Байршуулалтын шалгалт', 'Check points': 'Шалгах цэг',
        // A dug trench's drone point cloud (scene_inspection cloudDetails, products/scene_clouds
        // CLOUD_NOTE), 17 December 2026; drafts.
        'Drone point cloud': 'Нисгэгчгүй онгоцны цэгэн үүл', 'Drone point cloud flown': 'Цэгэн үүлийн нислэг',
        'Points drawn': 'Зурсан цэг',
        '{0} of {1} recorded points, one in each {2} cm cube': 'Бүртгэсэн {1} цэгээс {0}, {2} cm шоо бүрт нэг',
        'Cloud heights': 'Үүлийн өндөр',
        "{0} m added to its heights in {1} to give {2}, the view's heights": '{1} дахь өндөрт нь {0} m нэмж харагдацын өндөр болох {2}-г гаргасан',
        'PPK coverage': 'PPK-ийн хамрах хүрээ', 'Not recorded': 'Бүртгээгүй',
        "{0} % of the points timed within the base station's log, over {1} recordings": 'Цэгийн {0} % нь суурь станцын бүртгэлийн хугацаанд хэмжигдсэн, {1} бичлэгт',
        'Cloud against control points': 'Үүл ба хяналтын цэгүүд', 'None inside the cloud': 'Үүл дотор байхгүй',
        '{0} control points: the cloud lies {1}–{2} cm below them': '{0} хяналтын цэг: үүл тэдгээрээс {1}–{2} cm доор',
        '{0} control points: the cloud lies {1}–{2} cm above them': '{0} хяналтын цэг: үүл тэдгээрээс {1}–{2} cm дээр',
        '{0} control points: the cloud lies from {1} cm below to {2} cm above them': '{0} хяналтын цэг: үүл тэдгээрээс {1} cm доороос {2} cm дээш',
        'median {0} cm below': 'медиан нь {0} cm доор', 'median {0} cm above': 'медиан нь {0} cm дээр',
        "within DPP's limit of {0} cm": 'DPP-ийн {0} cm хязгаарт багтана', "beyond DPP's limit of {0} cm": 'DPP-ийн {0} cm хязгаараас хэтэрнэ',
        'Cloud source': 'Үүлийн эх сурвалж', 'DPP manifest {0}, block {1}': 'DPP-ийн манифест {0}, блок {1}',
        'Block': 'Блок', 'Recorded frame': 'Бүртгэсэн координатын систем', 'Step to EGM2008': 'EGM2008 хүртэлх зөрүү',
        'The median over {0} control points within {1} m (NMAD {2} cm)': '{1} m дотор орших {0} хяналтын цэгийн медиан (NMAD {2} cm)',
        'The recorded point nearest the centre of each {0} cm cube, in its recorded colour: a picture of the ground, not data':
            '{0} cm шоо бүрийн төвд хамгийн ойр бүртгэсэн цэг, бүртгэсэн өнгөөрөө: газрын дүрслэл, өгөгдөл биш',
        'Left out': 'Хассан', '{0} withheld and {1} noise points': 'Хасахаар тэмдэглэсэн {0}, шуугианы {1} цэг',
        'PPK log warning': 'PPK бүртгэлийн анхааруулга', '{0} of {1} recordings: {2}': '{1} бичлэгээс {0}: {2}',
        'Producer': 'Бэлтгэсэн', 'Manifest SHA-256': 'Манифестийн SHA-256', 'Cloud SHA-256': 'Үүлийн SHA-256',
        "A dug trench flown by drone carries the point cloud the drone photogrammetry pipeline (DPP) delivered for it. The cloud is read from its files only when it is first shown: opening the trench's details shows it, and a switch there or its tick under the trench in Drilling hides or shows it. It is drawn in its recorded colours, one point in each cube of the display spacing (the recorded point nearest the cube's centre), and its details say how many of the recorded points are drawn: a picture of the ground, not a measurement the view reads. Its heights are the cloud's raised by the step DPP measured from them to EGM2008, the view's heights. The ground is cut away over the cloud's footprint while it is shown, so where the cloud and the view's terrain model differ its edge shows a step. Its difference from DPP's control points is given as DPP measured it; the cloud is not moved to fit them.":
            'Нисгэгчгүй онгоцоор зураглагдсан ухсан суваг нь дроны фотограмметрийн боловсруулалтын системийн (DPP) түүнд хүлээлгэн өгсөн цэгэн үүлтэй. Үүлийг анх харуулах үед л файлаас нь уншина: сувгийн дэлгэрэнгүйг нээхэд харагдах бөгөөд тэнд байгаа унтраалга эсвэл Өрөмдлөг хэсэгт сувгийн доорх тэмдэглэгээгээр нууж, харуулна. Үүлийг бүртгэсэн өнгөөр нь, харуулах алхмын шоо бүрт нэг цэгээр (шооны төвд хамгийн ойр бүртгэсэн цэг) зурах бөгөөд дэлгэрэнгүйд нь бүртгэсэн цэгийн хэд нь зурагдсаныг заана: энэ нь газрын дүрслэл бөгөөд харагдацын уншдаг хэмжилт биш. Өндөр нь үүлийн өндрийг DPP-ийн хэмжсэн, харагдацын өндөр болох EGM2008 хүртэлх зөрүүгээр өргөсөн утга. Үүл харагдаж байх үед түүний талбайн дээрх газрын гадаргыг огтолж авдаг тул үүл болон харагдацын рельефийн загвар зөрүүтэй газарт ирмэг дээр нь шат харагдана. DPP-ийн хяналтын цэгүүдээс зөрөх зөрүүг DPP-ийн хэмжсэнээр өгнө; үүлийг тэдгээрт тааруулж зөөгөөгүй.',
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
        'Cell size': 'Нүдний хэмжээ', 'Not a mineralized body': 'Хүдэржсэн биет биш', 'Not given': 'Өгөөгүй',
        'Orientation': 'Сунал ба унал','Continuity': 'Үргэлжлэл', 'Geometry': 'Геометр', 'Property': 'Шинж чанар',
        'Median': 'Медиан', 'P10–P90': '10–90-р перцентиль', 'Cells read': 'Уншсан нүд', 'Variant': 'Хувилбар',
        'Cells kept': 'Үлдсэн нүд', 'Cutoff {0}': '{0} хязгаарын утга', 'Cut at {0}': '{0}-аар огтолсон','Not drawn': 'Зураагүй',
        'Tabular': 'Хавтан хэлбэртэй', 'Pipe-like': 'Хоолой хэлбэртэй', 'Lenticular': 'Мэшил хэлбэртэй', 'Irregular': 'Жигд бус хэлбэртэй',
        'horizontal': 'хэвтээ', 'shallow dipping': 'бага уналтай', 'moderately inclined': 'налуу', 'steeply inclined': 'их уналтай',
        'very steep': 'эгц уналтай', 'vertical': 'босоо',
        'Geophysical anomaly body': 'Геофизикийн гажлын биет', 'Interpreted geological body': 'Геологийн тайллын биет',
        'Model shell piece': 'Загварын бүрхүүлийн хэсэг',
        "Model cells at or above the shell's level, joined face to face: the model drawn at that level where the survey measured a contrast, not an anomaly body and not rock seen; it carries no deposit hypothesis.":
            'Бүрхүүлийн түвшинд буюу түүнээс дээш утгатай, талаараа нийлсэн загварын нүднүүд: судалгаагаар ялгарал хэмжигдсэн газарт загварыг тэр түвшинд зурсан дүрс, гажлын биет ч биш, нүдээр харсан чулуулаг ч биш; ордын таамаглал агуулаагүй.',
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
            'Хүдэржсэн биетийг зөвхөн өрөмдөж, шинжилгээ хийсэн интервалууд тодорхойлно; ашигт малтмалын баялгийн биетийг энд хэзээ ч оноохгүй.',
        'Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class: they are never taken from geophysics, and under the JORC Code these bodies are exploration information, not a mineral resource.':
            'Тоннаж, агуулга, нягт, агуулагдах металл, авалт, хөрс хуулалтын харьцаа ба баялгийн ангилал: эдгээрийг геофизикээс хэзээ ч гаргахгүй; JORC кодын дагуу эдгээр биет нь хайгуулын мэдээлэл бөгөөд ашигт малтмалын баялаг биш.',
        'One connected piece': 'Нэг холбоотой хэсэг', '{0} groups of cells touching face to face': 'талаараа шүргэлцсэн {0} бүлэг нүд',
        'No clear orientation': 'Тодорхой байрлалгүй',
        'No model of the view interprets its cells': 'Харагдацын аль ч загвар түүний нүднүүдийг тайлдаггүй',
        "Each model's own values in the body's cells, where the model interprets them: the median, and the 10th to 90th percentiles.":
            'Загвар бүрийн өөрийн утга биетийн нүднүүдэд, загвар тэдгээрийг тайлдаг газарт: медиан ба 10–90-р перцентиль.',
        '{0}°, vertical: no trend': '{0}°, босоо: чиглэлгүй', '{0}° towards {1}': '{1} чиглэлд {0}°',
        'Strike {0}, dip {1}° towards {2}': 'Сунал {0}, унал {2} чиглэлд {1}°',
        'Horizontal: no strike or dip direction': 'Хэвтээ: сунал ба уналын чиглэлгүй', 'Strike {0}, vertical': 'Сунал {0}, босоо',
        'None: horizontal': 'Байхгүй: хэвтээ', 'Either side: vertical': 'Аль ч тал руу: босоо',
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
        '{0} times across the cutoffs on one side of its level only: its edge on the other side was not tested':
            'түвшнийхээ зөвхөн нэг талын хязгааруудын хооронд {0} дахин: нөгөө талын хил нь шалгагдаагүй',
        'None: it is absent at a tested cutoff, so its size is known only where it is found':
            'Байхгүй: шалгасан хязгаарт биет илрээгүй тул хэмжээ нь зөвхөн илэрсэн түвшиндээ мэдэгдэнэ',
        'Not tested: every cutoff coincides with its own level': 'Шалгаагүй: бүх хязгаар өөрийнх нь түвшинтэй давхцдаг',
        '{0} m cells: no length is known more finely than a cell': '{0} m-ийн нүд: аль ч уртыг нүднээс нарийн мэдэх боломжгүй',
        // The note of a page written before 14 December 2026, which classed a piece of a shell a
        // geophysical anomaly body, for such a page drawn by this viewer (view_frames.with_viewer).
        "Each body's details give its characteristics, read from its own cells as the body inventory reads its bodies: where it lies; its shape from its spans along its principal axes (tabular and pipe-like at three times the next span, a judgement; lenticular and equant after Zingg, 1935); its strike, dip, dip direction, extents and true thickness only where it is tabular and not cut flat by the depth of investigation; the plunge and trend of its long axis only where it has one; what each model of the view reads in its cells; and how far it can be trusted. A deposit-hypothesis body is an interpreted geological body and any other a geophysical anomaly body; none is a mineralized body, which only drilled and assayed intervals define. Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class are not given: they are never taken from geophysics, and the company reports under the JORC Code, under which these bodies are exploration information, not a mineral resource.":
            "Биет бүрийн дэлгэрэнгүйд түүний шинж чанарыг биетийн бүртгэлийн уншдаг аргаар өөрийнх нь нүднүүдээс уншиж өгнө: хаана байрлах; үндсэн тэнхлэгүүдийн дагуух хэмжээнээс тогтоосон хэлбэр (хавтан ба хоолой хэлбэрийг дараагийн хэмжээнээс гурав дахин их байхаар, шинжээчийн дүгнэлтээр; мэшил ба изометр хэлбэрийг Зинг, 1935-ын дагуу); сунал, унал, уналын чиглэл, хэмжээ, жинхэнэ зузааныг зөвхөн хавтан хэлбэртэй бөгөөд судалгааны гүнд хавтгайгаар тасраагүй үед; урт тэнхлэгийн налуу ба чиглэлийг зөвхөн ийм тэнхлэгтэй үед; харагдацын загвар бүр түүний нүднүүдэд юу уншдаг; мөн хэр найдвартай болох. Ордын таамаглалын биет нь геологийн тайллын биет, бусад нь геофизикийн гажлын биет; аль нь ч хүдэржсэн биет биш: түүнийг зөвхөн өрөмдөж, шинжилгээ хийсэн интервалууд тодорхойлно. Тоннаж, агуулга, нягт, агуулагдах металл, авалт, хөрс хуулалтын харьцаа ба баялгийн ангиллыг өгөхгүй: эдгээрийг геофизикээс хэзээ ч гаргахгүй бөгөөд компани JORC кодын дагуу тайлагнадаг тул эдгээр биет нь хайгуулын мэдээлэл, ашигт малтмалын баялаг биш.",
        "Each body's details give its characteristics, read from its own cells as the body inventory reads its bodies: where it lies; its shape from its spans along its principal axes (tabular and pipe-like at three times the next span, a judgement; lenticular and equant after Zingg, 1935); its strike, dip, dip direction, extents and true thickness only where it is tabular and not cut flat by the depth of investigation; the plunge and trend of its long axis only where it has one; what each model of the view reads in its cells; and how far it can be trusted. A deposit-hypothesis body is an interpreted geological body and a coincidence volume a geophysical anomaly body; a piece of a shell is the model drawn at the shell's level, not an anomaly body. None is a mineralized body, which only drilled and assayed intervals define. Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class are not given: they are never taken from geophysics, and the company reports under the JORC Code, under which these bodies are exploration information, not a mineral resource.":
            "Биет бүрийн дэлгэрэнгүйд түүний шинж чанарыг биетийн бүртгэлийн уншдаг аргаар өөрийнх нь нүднүүдээс уншиж өгнө: хаана байрлах; үндсэн тэнхлэгүүдийн дагуух хэмжээнээс тогтоосон хэлбэр (хавтан ба хоолой хэлбэрийг дараагийн хэмжээнээс гурав дахин их байхаар, шинжээчийн дүгнэлтээр; мэшил ба изометр хэлбэрийг Зинг, 1935-ын дагуу); сунал, унал, уналын чиглэл, хэмжээ, жинхэнэ зузааныг зөвхөн хавтан хэлбэртэй бөгөөд судалгааны гүнд хавтгайгаар тасраагүй үед; урт тэнхлэгийн налуу ба чиглэлийг зөвхөн ийм тэнхлэгтэй үед; харагдацын загвар бүр түүний нүднүүдэд юу уншдаг; мөн хэр найдвартай болох. Ордын таамаглалын биет нь геологийн тайллын биет, давхцлын эзэлхүүн нь геофизикийн гажлын биет; бүрхүүлийн хэсэг нь загварыг бүрхүүлийн түвшинд зурсан дүрс бөгөөд гажлын биет биш. Аль нь ч хүдэржсэн биет биш: түүнийг зөвхөн өрөмдөж, шинжилгээ хийсэн интервалууд тодорхойлно. Тоннаж, агуулга, нягт, агуулагдах металл, авалт, хөрс хуулалтын харьцаа ба баялгийн ангиллыг өгөхгүй: эдгээрийг геофизикээс хэзээ ч гаргахгүй бөгөөд компани JORC кодын дагуу тайлагнадаг тул эдгээр биет нь хайгуулын мэдээлэл, ашигт малтмалын баялаг биш.",
        // The view drawn as its models' cells (the owner's decision of 9 December 2026); drafts.
        "Each shell and body is drawn as the surface where its model's values as inverted cross its level between the cell centres, nothing smoothed, or as the cells that hold it while Show bodies as blocks is on: solid inside the depth of investigation ({0}, the levels the holes are judged at), ground outside the run's footprint counted as unresolved, and faint, at {1} %, beyond it, since the readings constrain that ground too weakly to draw a body there. The share inside is the share of its cells, and a shell that lies wholly beyond it says so in its list. Each shell's details keep its run's qualification. {2}": 'Биет бүрийг загварынх нь урвуу бодлогын гаргасан утгууд нүдний төвүүдийн хооронд түвшинг нь давах гадаргуугаар, юу ч тэгшитгээгүй, эсвэл «Биетүүдийг блокоор харуулах» асаалттай үед түүнийг агуулсан нүднүүдээр зурсан: судалгааны гүн дотор ({0}; цооногуудыг үнэлэх түвшин) цул, ажиллагааны хамрах хүрээнээс гадуурх газрыг тодорхойлогдоогүй гэж тооцсон, харин түүнээс цааш {1} %-иар бүдэг, учир нь хэмжилт тэр газрыг биет зурахуйц хангалттай тодорхойлдоггүй. Доторх хувь нь нүднүүдийн хувь бөгөөд бүхэлдээ түүнээс цааш орших биет жагсаалтдаа үүнийгээ заана. Биет бүрийн дэлгэрэнгүй нь ажиллагааныхаа үнэлгээг хадгална. {2}',
        "Presentation only: a section's picture is drawn pixel by pixel as its note says it was made, each pixel a block of its own colour never blended with its neighbours. Far off, where several pixels fall in one pixel of the screen, it is drawn from levels each the average of the one above, so that a licence-wide view does not show one pixel in many for each pixel of the screen; a class picture is never averaged.": 'Зөвхөн дүрслэл: огтлолын зургийг тайлбарт нь бичсэн ёсоор пиксел пикселээр зурна: пиксел бүр хөршүүдтэйгээ холилдоогүй өөрийн өнгөний блок. Алсаас харахад дэлгэцийн нэг пикселд хэд хэдэн пиксел багтах үед түвшин бүр нь дээд түвшнийхээ дундаж байх түвшнүүдээс зурдаг тул тусгай зөвшөөрлийн хэмжээний харагдацад дэлгэцийн пиксел бүрт олон пикселийн зөвхөн нэг нь харагдахгүй; ангиллын зургийг хэзээ ч дундажлахгүй.',
        "Presentation only: every line keeps one width on the screen: the licence boundary a thin black line and the sub-areas' outlines a thin dashed black one, neither cased, then, each narrower than the one before and with a dark casing, the survey lines and the tracks and routes; a stretch of a line the ground or a body hides is not drawn; a snapshot draws a line as many times wider as its picture is larger. A drill hole is a line of one width on the screen however near it is. Focus, in a body's details, glides to the body, fades the rest, and opens the ground above it; Esc leaves.": 'Зөвхөн дүрслэл: шугам бүр дэлгэц дээр нэг өргөнтэй: тусгай зөвшөөрлийн хил нарийн хар шугам, участикуудын хүрээ нарийн хар тасархай шугам, аль аль нь хүрээгүй; дараа нь тус бүр өмнөхөөсөө нарийн, бараан хүрээтэй хэмжилтийн шугам, зам; газар эсвэл биетэд далдлагдсан шугамын хэсгийг зурахгүй; зураг авахад зургийн томрох хэрээр шугам өргөсөнө. Өрмийн цооног хэр ойроос харсан ч дэлгэц дээр нэг өргөнтэй шугам байна. Биетийн дэлгэрэнгүй дэх Төвлөрөх нь биет рүү гулсан очиж, бусдыг бүдгэрүүлж, дээрх газрыг нээнэ; Esc дарж гарна.',
        "Presentation only: a geological map's areas are filled on the ground in their classes' colours, each edged by a thin line, and fade with the ground.": 'Зөвхөн дүрслэл: геологийн зургийн талбайнуудыг газар дээр ангиллынх нь өнгөөр будаж, тус бүрийг нарийн шугамаар хүрээлсэн бөгөөд газартай хамт бүдгэрнэ.',
        "The drill runs' modelled fault surfaces, drawn solid, are listed under Geology, Structural geology.": 'Өрөмдлөгийн ажиллагаануудын загварчилсан хагарлын гадаргууг цулаар зурсан бөгөөд Геологи, Структур геологи хэсэгт жагсаасан.',
        'wholly beyond the depth of investigation; drawn faint': 'бүхэлдээ судалгааны гүнээс цааш; бүдгээр зурсан',
        'Faint, at {0} %: cells beyond the depth of investigation, which the readings constrain too weakly to draw as a body': 'Бүдэг, {0} %: судалгааны гүнээс цаашх нүднүүд; хэмжилт тэдгээрийг биет болгон зурахуйц хангалттай тодорхойлдоггүй',
        "Drawn see-through in its shell's colour, over the shell.": 'Биетийнхээ өнгөөр, биетийн дээгүүр нэвт харагдахаар зурсан.',
        // The legend's key of marks (the owner's request of 10 December 2026): the reviewer's
        // Геофизикийн гажлын биет and Биетүүдийг блокоор харуулах, the rest drafts.
        'What the marks mean': 'Тэмдгийн тайлбар',
        'Plain fill: a model shell or a deposit-hypothesis body': 'Энгийн будаг: загварын бүрхүүл эсвэл ордын таамаглалын биет',
        "A shell of susceptibility, chargeability, resistivity or conductivity, or a deposit-hypothesis body. A shell's colour says what was measured and its level on the quantity's fixed scale, which the colour bars below give; a deposit-hypothesis body's colour is named in its entry.":
            'Соронзон мэдрэх чадвар, цэнэглэгдэх чадвар, хувийн цахилгаан эсэргүүцэл эсвэл цахилгаан дамжуулах чанарын бүрхүүл, эсвэл ордын таамаглалын биет. Бүрхүүлийн өнгө нь юуг хэмжсэнийг болон тухайн хэмжигдэхүүний тогтмол шкал дээрх түвшинг нь заах бөгөөд утгыг нь доорх өнгөний шкалууд өгнө; ордын таамаглалын биетийн өнгийг доорх тэмдэглэгээнд нь нэрлэнэ.',
        'Diagonal stripes: magnetisation amplitude (MVI, {0})': 'Ташуу судал: соронзлолын далайц (MVI, {0})',
        'A magnetisation amplitude (MVI) shell, its certain core and widest extent. They share the susceptibility colour scale, so the stripes tell the two apart.':
            'Соронзлолын далайцын (MVI) бүрхүүл, түүний тодорхой цөм ба хамгийн өргөн хүрээ. Тэдгээр нь соронзон мэдрэх чадвартай нэг өнгөний шкалыг хуваалцдаг тул судлаар нь хоёрыг ялгана.',
        'Faint: cells beyond the depth of investigation': 'Бүдэг: судалгааны гүнээс цаашх нүднүүд',
        "See-through: a shell's certain core or widest extent": 'Нэвт харагдах: бүрхүүлийн тодорхой цөм эсвэл хамгийн өргөн хүрээ',
        "White glow, in three strengths: a deposit-hypothesis body's evidence": 'Цагаан гэрэлтэлт, гурван хүчээр: ордын таамаглалын биетийн нотолгоо',
        "Coloured dot on a label: the body's leading deposit model": 'Шошгон дээрх өнгөт цэг: биетийн тэргүүлэх ордын загвар',
        "In its leading deposit model's colour, whatever the body is filled in.": 'Биет ямар өнгөөр будагдсанаас үл хамааран тэргүүлэх ордын загварынх нь өнгөөр.',
        'Sky blue: ground both magnetic and chargeable': 'Цэнхэр: соронзон бөгөөд цэнэглэгдэх газар',
        'A coincidence volume: the cells a magnetic body and a chargeable body both hold.': 'Давхцлын эзлэхүүн: соронзон биет ба цэнэглэгдэх биет хоёулаа эзэлсэн нүднүүд.',
        'Bodies drawn as the surface between the cell centres': 'Биетүүдийг нүднүүдийн төв хоорондох гадаргуугаар зурсан',
        "Show bodies as blocks (raw, true cells), under Display, draws them as their model's cells instead.":
            'Харагдац доорх «Биетүүдийг блокоор харуулах (түүхий, бодит нүднүүд)» нь тэдгээрийг загварынх нь нүднүүдээр зурна.',
        "Bodies drawn as their model's raw cells": 'Биетүүдийг загварынх нь түүхий нүднүүдээр зурсан',
        'Show bodies as blocks (raw, true cells), under Display, is on.': 'Харагдац доорх «Биетүүдийг блокоор харуулах (түүхий, бодит нүднүүд)» асаалттай байна.',
        'Solid black line: the licence boundary': 'Хар тасралтгүй шугам: тусгай зөвшөөрлийн хил',
        'Ticks and an arrow on an IP line: its stations and the way its chainage runs': 'ӨТ шугам дээрх хөндлөн зураас ба сум: шугамын цэгүүд ба зай өсөх чиглэл',
        'Black stepped line on a section: the depth of investigation': 'Огтлол дээрх хар шатлалт шугам: судалгааны гүн',
        'It steps along the boundary between the cells inside the judged depth of investigation and the faint cells beyond it.':
            'Үнэлсэн судалгааны гүн доторх нүднүүд болон түүнээс цаашх бүдэг нүднүүдийн заагаар шатлан явна.',
        'Thin black line on an IP section: the depth of investigation': 'ӨТ-ийн огтлол дээрх нарийн хар шугам: судалгааны гүн',
        "As the IP package draws it, over a light edge; the section's entry says how it is found.":
            'ӨТ багцын зурдаг ёсоор, цайвар хүрээтэй; хэрхэн тодорхойлсныг огтлолын тайлбарт бичсэн.',
        "Dashed black line on an IP section: its run's chargeable threshold": 'ӨТ-ийн огтлол дээрх хар тасархай шугам: ажиллагааных нь цэнэглэгдэх босго',
        'As the IP package draws it, only where the chargeability above the depth of investigation reaches the threshold.':
            'ӨТ багцын зурдаг ёсоор, зөвхөн судалгааны гүнээс дээших цэнэглэгдэх чадвар босгод хүрсэн газарт.',
        'Drawn as': 'Зурсан байдал',
        "Its model's cells of {0} m, as inverted; none smoothed": 'Загварынх нь {0} m-ийн нүднүүд, урвуу бодлогын гаргасан хэвээр; тэгшитгэлгүй',
        '{0} of its cells': 'нүднүүдийнх нь {0}',
        'Beyond the depth of investigation': 'Судалгааны гүнээс цааш', 'Beyond the depth of investigation (faint)': 'Судалгааны гүнээс цааш (бүдэг)',
        'Its cells beyond the judged depth of investigation are drawn faint, at {0} %: the readings constrain them too weakly to draw as a body': 'Үнэлсэн судалгааны гүнээс цаашх нүднүүдийг нь {0} %-иар бүдэг зурсан: хэмжилт тэдгээрийг биет болгон зурахуйц хангалттай тодорхойлдоггүй',
        "The piece's {0} model cells of {1} m": 'Хэсгийн {1} m-ийн {0} загварын нүд',
        "No drill calculation's proposed holes in this view are aimed at the region the hole names": 'Энэ харагдац дахь аль ч өрөмдлөгийн тооцооны санал болгосон цооног тухайн цооногийн нэрлэсэн бүс рүү чиглээгүй',
        // Geology, by the headings of a geological map's legend (scene_geology), 9 December 2026.
        'Structural geology': 'Структур геологи',
        'Hydrothermal alteration': 'Гидротермаль хувирал',
        'Mineralization': 'Хүдэржилт',
        'Structural controls': 'Хүдэржилтийг хянагч структур',
        'Fault zone': 'Хагарлын бүс',
        'Fracture': 'Ан цав',
        'Fracture zone': 'Ан цавшлын бүс',
        'Shear zone': 'Шилжилтийн бүс',
        'Crushed rock zone': 'Бутралын бүс',
        'Breccia zone': 'Брекчийн бүс',
        'Fold': 'Атираа',
        'Anticline': 'Антиклиналь',
        'Syncline': 'Синклиналь',
        'Lineament (unreviewed draft)': 'Шугаман структур (хянагдаагүй ноорог)',
        'Fault intersection': 'Хагарлын огтлолцол',
        'Geological contact': 'Геологийн хил зааг',
        'Measured structures': 'Хэмжсэн структур',
        'Undifferentiated structure': 'Ялгаагүй структур',
        'Modelled fault surfaces': 'Загварчилсан хагарлын гадаргуу',
        'Alteration zone': 'Хувирлын бүс',
        'Silicification': 'Цахиуржилт',
        'Sericitization': 'Серицитжилт',
        'Chloritization': 'Хлоритжилт',
        'Argillic alteration': 'Аргиллитжилт',
        'Potassic alteration': 'Калийн хувирал',
        'Propylitic alteration': 'Пропилитжилт',
        'Iron-oxide alteration': 'Төмрийн исэлжилт',
        'Greisen': 'Грейзенжилт',
        'Skarn': 'Скарнжилт',
        'Mineralization zone': 'Хүдэржилтийн бүс',
        'Mineralized vein': 'Хүдэржсэн судал',
        'Mineral occurrence': 'Хүдэржилтийн илрэл',
        'Dilation zone': 'Тэлэлтийн бүс',
        'Favourable contact': 'Таатай хил зааг',
        // A geological map's layer and its units' details (scene_geology.ROCK_UNITS, MAPPED;
        // geology_map.UNDESCRIBED), and the classes of the traces the geology package read.
        'Rock units': 'Чулуулгийн нэгжүүд', 'not described on the source map': 'эх зураг дээр тайлбарлаагүй',
        'unit': 'нэгж', 'name': 'нэр', 'age': 'нас', 'description': 'тайлбар', 'description in English': 'англи тайлбар',
        'licence unit': 'тусгай зөвшөөрлийн зургийн нэгж', 'map': 'зураг', 'map scale': 'зургийн масштаб',
        'Mapped fault': 'Зурагласан хагарал', 'Mapped fracture': 'Зурагласан ан цав',
        'Mapped geological contact': 'Зурагласан геологийн хил зааг', 'Mapped vein': 'Зурагласан судал',
        'Mapped dyke': 'Зурагласан дайк', 'Mapped bedding': 'Зурагласан үелэл', 'Mapped foliation': 'Зурагласан сланцлаг',
        'Mapped undifferentiated structure': 'Зурагласан ялгаагүй структур',
        "Geology draws the licence's mapped geology on the ground as its sources deliver it, nothing interpolated or smoothed: each declared geological map's units as polygons in the colour standard's geology colours (Lithology); the structures the geology package read, a layer for each type, and the attitudes measured, each a strike line with a tick towards its dip (Structural geology); the alteration and mineralization the source maps record (Hydrothermal alteration, Mineralization); and the structural controls derived from mapped structures by stated rules (Structural controls). A point is drawn as a small filled circle.": "Геологи нь тусгай зөвшөөрлийн зураглагдсан геологийг эх сурвалжийнх нь өгсөн хэвээр газар дээр зурна, юу ч интерполяцлаагүй, тэгшитгээгүй: тодорхойлсон геологийн зураг бүрийн нэгжүүдийг өнгөний стандартын геологийн өнгөөр олон өнцөгтөөр (Чулуулгийн төрөл); геологийн багцын уншсан структуруудыг төрөл бүрээр тусдаа давхаргаар, хэмжсэн байрлал бүрийг уналын зүг рүү зурвастай суналын шугамаар (Структур геологи); эх зургуудын бүртгэсэн хувирал ба хүдэржилтийг (Гидротермаль хувирал, Хүдэржилт); мөн зураглагдсан структуруудаас тодорхой дүрмээр гаргасан структурын хяналтуудыг (Хүдэржилтийг хянагч структур). Цэгийг жижиг дүүргэсэн дугуйгаар зурна.",
        "Lineaments (unreviewed draft) are the terrain run's machine draft from the hillshades, which no geologist has reviewed: context, never a structural control. Lines drawn from a magnetic grid's tilt derivative are left out, being derived from an interpolated grid.": "Шугаман структур (хянагдаагүй ноорог) нь рельефийн ажиллагааны сүүдэрлэлтээс машинаар гаргасан, ямар ч геологич хянаагүй ноорог: орчны мэдээлэл, хэзээ ч структурын хяналт биш. Соронзон торын налалтын уламжлалаас зурсан шугамуудыг интерполяцлагдсан тороос гаргасан тул оруулаагүй.",
        "Structural controls come from mapped structures alone, never from lineaments: a fault intersection is where two mapped faults cross at the geology package's minimum angle or more; a dilation zone is a piece of a mapped fault turned from the fault's own trend by the package's bend threshold or more, a candidate site that would open under the sense of slip named, which the map does not record; a favourable contact is an intrusive contact a source map records, or where a declared intrusive unit meets another bedrock unit of the same map. Each rule's numbers are in its layer's details.": "Хүдэржилтийг хянагч структурыг зөвхөн зураглагдсан структураас гаргана, шугаман структураас хэзээ ч гаргахгүй: хагарлын огтлолцол нь зураглагдсан хоёр хагарал геологийн багцын хамгийн бага өнцгөөс багагүй өнцгөөр огтлолцох газар; тэлэлтийн бүс нь зураглагдсан хагарлын өөрийн чиглэлээсээ багцын тахирлын босгоос багагүй эргэсэн хэсэг бөгөөд нэрлэсэн шилжилтийн чиглэлд нээгдэж болох, зураг дээр бүртгэгдээгүй боломжит байршил; таатай хил зааг нь эх зургийн бүртгэсэн интрузив хил зааг, эсвэл тодорхойлсон интрузив нэгж тухайн зургийн өөр үндсэн чулуулгийн нэгжтэй нийлэх газар. Дүрэм бүрийн тоонууд давхаргынх нь дэлгэрэнгүйд бий.",
        "Alteration and mineralization zones are geological observations as their source maps record them, not Mineral Resources or Ore Reserves under the JORC Code: they say where alteration or mineralization was seen at surface, not how much metal lies there.": "Хувирал ба хүдэржилтийн бүсүүд нь эх зургуудын бүртгэсэн геологийн ажиглалт бөгөөд JORC кодын дагуух ашигт малтмалын баялаг буюу нөөц биш: хувирал эсвэл хүдэржилтийг гадаргад хаана ажигласныг заана, тэнд хэр их металл байгааг биш.",
        "a geological observation at surface, not a Mineral Resource or Ore Reserve (JORC Code)": "гадаргын геологийн ажиглалт, ашигт малтмалын баялаг буюу нөөц биш (JORC код)",
        "Crossing of mapped faults": "Зураглагдсан хагарлуудын огтлолцол",
        "Intrusive contact": "Интрузив хил зааг",
        "Terrain lineament (unreviewed machine draft)": "Рельефийн шугаман структур (хянагдаагүй машин ноорог)",
        "Opens under dextral slip": "Баруун талын шилжилтээр нээгдэнэ",
        "Opens under sinistral slip": "Зүүн талын шилжилтээр нээгдэнэ",
    };
    // The sentences the pipeline writes into the page around a name or a number. Each {0}, {1}
    // stands for what the sentence holds there, which stays as recorded unless the licence's
    // translations name it.
    const PATTERNS: [string, string][] = [
        // The notes on the deposit bodies, the proposed holes and the proposed trenches, whose bands'
        // bounds the pipeline fills in from deposit_bands ({0} weak below, {1} positive from, {2}
        // strong from, {3} very strong from: scene_deposits.DEPOSIT_NOTE, proposed_holes.PROPOSED_NOTE,
        // proposed_trenches.PROPOSED_TRENCH_NOTE).
        ["Deposit-hypothesis bodies are the bodies a deposit-hypotheses run ranked: each the body inventory's base body of a magnetic model or a joint 3-D IP chargeability fit (its interpretable cells at or above the model's 90th percentile, or the model's floor where that is higher), found in the same model of this view's runs and drawn only where it holds the footprint and depths the run recorded, drawn as every body is: the surface where its model's value crosses the body's level between the cell centres, nothing smoothed, or its cells while Show bodies as blocks, under Display, is on. Each is labelled with its rank in its area, its leading deposit model, that model's weighted support ratio against barren ground (SR) and the band of its evidence (very strong, strong, positive or weak, the bands of the glow below), and where bodies of equal evidence share a rank and model, so that two labels would read the same, with its name too, as the list and its details name it; the models' weights, and whether its run ranks barren ground first with barren ground's weight, are in its details. In each area the bodies are ranked by their leading deposit model's weighted support ratio against barren ground, highest first, equal ratios sharing a rank; the bodies the run assigned to no area are ranked among themselves. Every body is shown when the page opens, solid whether it glows or not. Its colour can say what was measured: each is filled in the colour of the quantity of the model it was found in, chargeability yellow and magnetic susceptibility or magnetisation red (resistivity or conductivity green), one colour for each quantity and not by value. Its deposit type is the dot on its label, in its leading deposit model's colour, which the legend and the layer tree give too; Colour bodies by deposit model, under Display, fills the bodies in their models' colours instead, and is on when the page opens. Its white glow says how strong the evidence is, by that model's weighted support ratio against barren ground: no glow below {0}, a faint glow from {1} to {2} (positive evidence in the categories Kass and Raftery, 1995, give for a Bayes factor, a convention here since this ratio is not one), a bright glow from {2} to {3} (strong) and the brightest from {3} (very strong). A body the run ranks barren ground first for, barren ground likelier than every deposit model, is drawn as the rest are and glows by the same rule; its details say barren ground is first. Every body shown is labelled, whatever its support ratio, and with Label every anomaly body, under Display, off, one too weak to glow only while the pointer is over it or its details are open; where the labels crowd, the label of a body whose run ranks barren ground first gives way to the others, and the card the pointer shows over a body names it. The glow is presentation only: its white lies on the body and in a halo about fifteen pixels wide around it on the screen, and is no part of the data. A support ratio says how many times likelier the body's evidence is under the model than under a barren rock unit, by the catalogue's drafted likelihoods alone; a relative weight is conditional on those likelihoods and the licence's priors. Neither is the probability that a deposit exists. Lowering the opacity of bodies and shells, under Display, draws them see-through, still glowing. A body is a piece of a shell of the inversion it was found in, so the two occupy the same cells: the body is shown when the page opens and the shell hidden, one tick away under Geophysics, and with both shown the body is drawn over its shell. Where the view draws the shell at the body's own level, the piece of it that holds the body names the body in its details, with a link to it.",
            "Ордын таамаглалын биетүүд нь ордын таамаглалын ажиллагааны эрэмбэлсэн биетүүд: тус бүр нь соронзон загвар эсвэл хамтарсан 3D ӨТ-ийн цэнэглэгдэх чадварын тохирлын биетийн бүртгэлийн үндсэн биет (загварын 90-р перцентиль, эсвэл түүнээс өндөр бол загварын доод хязгаараас дээш тайлбарлах боломжтой нүднүүд) бөгөөд энэ харагдацын ажиллагаануудын мөн тэр загвараас олж, ажиллагааны бүртгэсэн ул мөр ба гүнтэй таарсан тохиолдолд л зурж, бусад биетийн адил зурсан: загварынх нь утга биетийн түвшинг нүдний төвүүдийн хооронд давах гадаргуугаар, юу ч тэгшитгээгүй, эсвэл Харагдац хэсгийн «Биетүүдийг блокоор харуулах» асаалттай үед нүднүүдээр нь. Тус бүрийг талбай дахь эрэмбэ, тэргүүлэх ордын загвар, тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа (SR), нотолгооны зэрэглэлээр нь (доорх гэрэлтэлтийн зэрэглэлүүд: маш хүчтэй, хүчтэй, эерэг эсвэл сул) нэрлэсэн бөгөөд ижил нотолгоотой биетүүд нэг эрэмбэ, нэг загвартай тул хоёр шошго адилхан уншигдах бол жагсаалт болон дэлгэрэнгүйд нэрлэдгээр нь мөн нэрээр нь нэрлэнэ; загваруудын жин, ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн эсэх, хүдэржилтгүй чулуулгийн жинг дэлгэрэнгүй нь өгнө. Талбай бүрт биетүүдийг тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар нь ихээс бага руу эрэмбэлж, ижил харьцаатай биетүүд нэг эрэмбэ хуваалцана; ажиллагаа аль ч талбайд хамааруулаагүй биетүүдийг хооронд нь эрэмбэлнэ. Хуудас нээгдэхэд бүх биет гэрэлтдэг эсэхээс үл хамааран цул харагдана. Өнгө нь юу хэмжсэнийг заах боломжтой: биет бүрийг олдсон загварынх нь хэмжигдэхүүний өнгөөр будна, цэнэглэгдэх чадварыг шараар, соронзон мэдрэмж эсвэл соронзлолыг улаанаар (хувийн цахилгаан эсэргүүцэл эсвэл цахилгаан дамжуулах чанарыг ногооноор), хэмжигдэхүүн бүрт нэг өнгө, утгаар нь биш. Ордын төрөл нь шошгон дээрх тэргүүлэх ордын загварынх нь өнгөтэй цэг бөгөөд тэмдэглэгээ ба давхаргын мод мөн үүнийг өгнө; Харагдац хэсгийн «Биетүүдийг ордын загвараар будах» нь биетүүдийг оронд нь загваруудынх нь өнгөөр будах бөгөөд хуудас нээгдэхэд асаалттай байна. Цагаан гэрэлтэлт нь нотолгоо хэр хүчтэйг тэр загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар заана: {0}-аас бага бол гэрэлтэхгүй, {1}-аас {2} бүдэг гэрэлтэлт (Касс ба Рафтерийн (1995) Байесийн факторт өгсөн ангиллаар эерэг нотолгоо; харьцаа нь Байесийн фактор биш тул энд тохиролцоо болгон хэрэглэнэ), {2}-оос {3} тод гэрэлтэлт (хүчтэй), {3}-аас эхлэн хамгийн тод (маш хүчтэй). Ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн, өөрөөр хэлбэл хүдэржилтгүй чулуулаг ордын бүх загвараас илүү магадлалтай биетийг бусдын адил зурж, мөн дүрмээр гэрэлтүүлнэ; хүдэржилтгүй чулуулаг нэгдүгээрт гэдгийг дэлгэрэнгүй нь заана. Харагдаж буй биет бүрийг дэмжлэгийн харьцаанаас үл хамааран шошголох бөгөөд Харагдац хэсгийн «Гажлын биет бүрийг шошголох»-ыг унтраасан үед гэрэлтэхгүй биетийг зөвхөн заагч дээр нь байх эсвэл дэлгэрэнгүй нь нээлттэй үед шошголно; шошгууд бөөгнөрсөн газарт ажиллагаа хүдэржилтгүй чулуулгийг нэгдүгээрт эрэмбэлсэн биетийн шошго бусдад байраа тавьж өгөх бөгөөд заагчийг биет дээр байлгахад гарах карт түүнийг нэрлэнэ. Гэрэлтэлт нь зөвхөн дүрслэл: түүний цагаан өнгө биет дээр болон дэлгэц дээр биетийг тойрсон арван тав орчим пикселийн өргөнтэй гэрэлт хүрээнд байх бөгөөд өгөгдлийн хэсэг биш. дэмжлэгийн харьцаа нь биетийн нотолгоо хүдэржилтгүй чулуулгийн нэгжээс тухайн загварын дор хэд дахин илүү магадлалтайг зөвхөн каталогийн төсөл үнэний хувь бүхий функцуудаар хэлнэ; харьцангуй жин нь эдгээр функц ба тусгай зөвшөөрлийн априори магадлалаас хамаарна. Аль нь ч орд байх магадлал биш. Харагдац хэсгийн «Биет ба бүрхүүлийн тод байдал»-ыг багасгавал тэдгээрийг гэрэлтэлтийг нь хэвээр нэвт харагдахаар зурна. Биет нь олдсон урвуу бодлогынхоо бүрхүүлийн нэг хэсэг тул хоёулаа нэг нүднүүдийг эзэлнэ: хуудас нээгдэхэд биет харагдаж, бүрхүүл нуугдсан байх бөгөөд Геофизик бүлгээс нэг товшилтоор асна; хоёулаа харагдах үед биетийг бүрхүүлийнх нь дээр зурна. Харагдац бүрхүүлийг биетийн өөрийнх нь түвшинд зурсан бол биетийг агуулсан бүрхүүлийн хэсэг дэлгэрэнгүйдээ биетийг нэрлэж, түүн рүү холбоос өгнө."],
        ["Proposed drill holes are the holes the drill calculations designed, as their drill packages draw them: each drawn in the colour its drill package draws it in, by its place in its calculation's programme (the first hole lime, the later ones orange, gold, dark orchid, chocolate, hot pink and slate blue in turn, a Pareto-optimal option deep sky blue), a continuous line along its planned straight path and a sleeve wider over its predicted target interval, from the run's median entry to its median exit, where the drilled holes are neon magenta and the historical holes sage green. A hole's class (a resource hole, an exploration hole or not worth drilling, as its hole-value run classes it at its base rate of record, its details giving its class and value at each published base rate; not classed where no hole-value run values it) is not its colour: its row in the list and its details name it. The best-ranked hole of each drill calculation is drawn wider. Where a calculation drew contingent plans, its programme holes and the holes the plans name are drawn, whatever their class; otherwise its programme and Pareto-optimal options, less the options and target holes a hole-value run classes as not worth drilling. A hole's value of information is about the target its details name as tested; the values of holes about the same target are alternatives, not a sum. A planned path is not a drilled one, and its intervals are predictions over the calculation's plausible models. Each hole carries its tier: a target hole is aimed at a target volume; a near-miss hole (its id carries NM) at ground whose persistence came near the bar without clearing it, at any depth, proposed beside the target holes or in their place; a deposit-body hole (DB) through a deposit-hypothesis body that glows, its leading deposit model's weighted support ratio against barren ground at least {1}, brightest body first, where no hole proposed before it already runs through the body, drawn a sleeve wider over its stretch through the body, and its details name the body; a best exploration hole (EX) at the ground closest to being a target, only where the calculation proposes no target, near-miss or deposit-body hole. Near-miss, deposit-body and best exploration holes are not target holes, and their details say so. A calculation whose realisations are drawn from its deposit types without barren ground plans conditional on a deposit being present: its holes, their predicted intervals, chances and values are what they would be if a deposit of one of those types is there, and do not weigh the chance that none is.",
            "Санал болгож буй өрмийн цооногууд нь өрөмдлөгийн тооцоонуудын зураг төсөлдсөн цооногууд бөгөөд өрөмдлөгийн багцуудтай адил зурсан: цооног бүрийг өрөмдлөгийн багцад нь зурагдсан өнгөөр, тооцооныхоо хөтөлбөр дэх байраар (эхний цооног шар ногоон, дараагийнхууд нь ээлжлэн улбар шар, алтлаг шар, бараан нил ягаан, шоколадан бор, тод ягаан, шифер хөх, Парето-оновчтой хувилбар тэнгэрийн цэнхэр), төлөвлөсөн шулуун чиглэлийн дагуу тасралтгүй шугамаар, таамагласан зорилтот интервал дээр нь (ажиллагааны медиан орох цэгээс медиан гарах цэг хүртэл) илүү өргөн ханцуйгаар зурсан бол өрөмдсөн цооногуудыг неон ягаан, түүхэн цооногуудыг саарал ногоон өнгөөр зурна. Цооногийн ангилал (цооногийн үнэ цэнийн ажиллагаа үндсэн суурь давтамжаараа ангилсан нөөцийн цооног, хайгуулын цооног эсвэл өрөмдөх үнэ цэнэгүй; дэлгэрэнгүй нь хэвлэн нийтлэгдсэн суурь давтамж тус бүрээрх ангилал, үнэ цэнийг өгнө; цооногийн үнэ цэнийн ажиллагаа үнэлээгүй бол ангилаагүй) нь өнгөөр илэрхийлэгдэхгүй: жагсаалт дахь мөр болон дэлгэрэнгүй нь түүнийг нэрлэнэ. Өрөмдлөгийн тооцоо бүрийн хамгийн өндөр эрэмбэтэй цооногийг илүү өргөн зурсан. Тооцоо нөхцөлт төлөвлөгөө гаргасан бол түүний хөтөлбөрийн цооногууд болон төлөвлөгөөнүүдийн нэрлэсэн цооногуудыг ангиллаас үл хамааран зурна; эс бөгөөс хөтөлбөр болон Парето-оновчтой хувилбаруудыг, цооногийн үнэ цэнийн ажиллагаа өрөмдөх үнэ цэнэгүй гэж ангилсан хувилбарууд болон зорилтот цооногуудыг хасаж зурна. Цооногийн мэдээллийн үнэ цэнэ нь дэлгэрэнгүйд нь шалгах зорилт гэж заасан зорилтын тухай; нэг зорилтын тухай цооногуудын үнэ цэнэ нь бие биеэ орлох хувилбарууд бөгөөд тэдгээрийг нэмэхгүй. Төлөвлөсөн чиглэл нь өрөмдсөн цооног биш бөгөөд интервалууд нь тооцооны боломжит загварууд дээрх таамаглал юм. Цооног бүр өөрийн түвшинтэй: зорилтот цооног нь зорилтот эзлэхүүн рүү чиглэнэ; зорилтод ойртсон газрын цооног (дугаартаа NM агуулна) нь тогтвортой байдал нь босгод ойртсон боловч давж гараагүй газар руу гүнээс үл хамааран чиглэх бөгөөд зорилтот цооногуудын хажуугаар эсвэл тэдгээрийн оронд санал болгогдоно; ордын биетийн цооног (DB) нь тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа нь {1}-аас багагүй, гэрэлтэж буй ордын таамаглалын биетийг дайрах бөгөөд хамгийн тод биетээс эхлэн, өмнө нь санал болгосон цооног тухайн биетийг дайраагүй үед санал болгогдож, биетийг дайрах хэсэгтээ илүү өргөн ханцуйгаар зурагдах ба дэлгэрэнгүйд нь биетийг нэрлэнэ; хамгийн сайн хайгуулын цооног (EX) нь зорилт болоход хамгийн ойр газар руу чиглэх бөгөөд тооцоо зорилтот, зорилтод ойртсон газрын эсвэл ордын биетийн цооног санал болгоогүй үед л санал болгогдоно. Зорилтод ойртсон газрын, ордын биетийн болон хамгийн сайн хайгуулын цооногууд нь зорилтот цооног биш бөгөөд дэлгэрэнгүйд нь үүнийг заасан. Хувилбаруудаа хүдэржилтгүй чулуулгийг оруулалгүйгээр ордын төрлүүдээсээ сугалдаг тооцоо орд байгаа гэсэн нөхцөлд төлөвлөнө: түүний цооногууд, тэдгээрийн таамагласан интервал, магадлал, үнэ цэнэ нь эдгээр төрлийн аль нэг орд тэнд байвал ямар байхыг харуулах бөгөөд орд огт байхгүй байх магадлалыг тооцохгүй."],
        ["Proposed trenches are the programme trenches the drill calculations designed across each ground that reaches the surface: a target volume, a near miss (its id carries NM; ground that came near a target without becoming one, trenched whether or not a hole is also proposed into it), a shared surface anomaly (SA; shallow ground where at least two kinds of surface evidence argue for a target) or a deposit-hypothesis body that glows and comes within a trench's depth of the ground (DB; its leading deposit model's weighted support ratio against barren ground at least {1}, trenched whether or not a hole is also proposed through it). Near misses, shared anomalies and deposit bodies are not targets. Each is laid as a straight line across the strike of the structure near it where one is known, and dug as the terrain allows: a trench on gentle ground, a stepped trench on steeper ground, pits where it is too steep for a trench, nothing where it is too steep for pits. A ground whose strike is known may have several, laid parallel along it at the spacing of the stage of work while each adds enough to what the ones chosen before it tell; they are named after the first, with -2, -3 and so on in their order along the strike, and together test whether the ground continues along strike. The view cuts each into the ground as its design states it, in one brown, labelled with its id: every stretch dug as a trench a channel to the design's depth, its floor level and the design's width, its walls upright for their lowest 1.52 m and sloped above that as the design slopes them; every stretch dug as a stepped trench the same channel in level benches 5 m long with an upright step between them; every pit a square pit of the design's size; and the stretches dug neither way left as ground. Far off, where a channel is too narrow to see, a line along it in the same brown keeps its dug stretches in sight, ticked across at each bench and squared at each pit, over a wider band in a deposit body's colour where it opens that body. Hiding a trench gives the ground back. The calculation ranks the trenches by what they would settle, the information their channel samples would give about its competing interpretations, and its details give each one's dimensions, volume to dig, channel samples and, where prices are declared, cost. A deposit-body trench is proposed for what its channel samples would tell about its body's deposit models; where a hole-value run has valued it, its details give its class and value at the run's base rate of record and at each published base rate, and its cost, as a deposit-body hole's do. A planned trench is not a dug one: the brown channel is a plan, not a logged wall, and its target metres are predictions over the calculation's plausible models.",
            "Санал болгож буй сувгууд нь өрөмдлөгийн тооцоонуудын төлөвлөсөн хөтөлбөрийн сувгууд бөгөөд газрын гадаргад хүрдэг газар бүрийг хөндлөн огтолно: зорилтот эзлэхүүн, зорилтод ойртсон газар (дугаартаа NM агуулна; зорилт болоход ойртсон боловч болоогүй газар; түүн рүү цооног бас санал болгосон эсэхээс үл хамааран суваг гаргана), гадаргын хамтын гажил (SA; гадаргын нотолгооны дор хаяж хоёр төрөл зорилтын талд байгаа гүехэн газар) эсвэл гэрэлтэж буй, газрын гадаргаас сувгийн гүнд багтах ордын таамаглалын биет (DB; тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаа нь {1}-аас багагүй; түүгээр цооног бас санал болгосон эсэхээс үл хамааран суваг гаргана). Зорилтод ойртсон газар, хамтын гажил болон ордын биет нь зорилт биш. Суваг бүрийг ойролцоох бүтцийн суналын чиглэл мэдэгдэж байвал түүнийг хөндлөн огтлох шулуун шугамаар тавьж, рельефийн боломжоор ухна: зөөлөн налуутай газарт суваг, илүү эгц газарт шатлалтай суваг, суваг ухахад хэт эгц газарт шурф, шурф ухахад хэт эгц газарт юу ч ухахгүй. Суналын чиглэл нь мэдэгдэж буй газарт өмнө сонгосон сувгуудын өгөх мэдээлэлд суваг бүр хангалттай нэмэр оруулж байх хүртэл ажлын үе шатны зайгаар суналын дагуу зэрэгцээ хэд хэдэн суваг тавьж болно; тэдгээрийг эхний сувгийн дугаараар нэрлэж, суналын дагуух дарааллаар нь -2, -3 гэх мэтээр дугаарлах бөгөөд хамтдаа газар суналын дагуу үргэлжлэх эсэхийг шалгана. Харагдац суваг бүрийг зураг төсөлд нь заасны дагуу газарт ухаж, нэг хүрэн өнгөөр зурж, дугаараар нь тэмдэглэнэ: суваг хэлбэрээр ухах хэсэг бүр нь зураг төслийн гүн хүртэлх ховил бөгөөд ёроол нь тэгш, зураг төслийн өргөнтэй, хана нь доод 1.52 м-тээ босоо, түүнээс дээш зураг төслийн заасан налуугаар налуу; шатлалтай сувгаар ухах хэсэг бүр нь 5 м урт тэгш шатуудаар ухсан мөн ийм ховил бөгөөд шат хооронд босоо гишгүүртэй; шурф бүр нь зураг төслийн хэмжээтэй дөрвөлжин шурф; аль ч аргаар ухахгүй хэсгүүдийг газар хэвээр нь үлдээнэ. Холоос ховил нь харагдахааргүй нарийн үед түүний дагуух мөн тэр хүрэн шугам ухах хэсгүүдийг нь харуулж, шат бүрд хөндлөн зураас, шурф бүрд дөрвөлжин тэмдэгтэй, ордын биетийг нээх хэсэгтээ тухайн биетийн өнгөтэй илүү өргөн зурвас дээр зурагдана. Сувгийг нуувал газар буцаж харагдана. Тооцоо нь сувгуудыг тодруулах зүйлээр нь, тухайлбал ховилын дээж нь өрсөлдөгч тайлбаруудын тухай өгөх мэдээллээр нь эрэмбэлэх бөгөөд дэлгэрэнгүйд нь суваг бүрийн хэмжээс, ухах эзлэхүүн, ховилын дээжийн тоо, үнэ тодорхойлсон бол зардлыг өгнө. Ордын биетийн сувгийг ховилын дээж нь биетийн ордын загваруудын тухай өгөх мэдээллийн төлөө санал болгоно; цооногийн үнэ цэнийн ажиллагаа түүнийг үнэлсэн бол дэлгэрэнгүйд нь ордын биетийн цооногийнх шиг ажиллагааны үндсэн суурь давтамж болон хэвлэн нийтлэгдсэн суурь давтамж тус бүрээрх ангилал, үнэ цэнэ, мөн зардлыг өгнө. Төлөвлөсөн суваг нь ухсан суваг биш: хүрэн ховил нь төлөвлөгөө бөгөөд бүртгэсэн хана биш, түүний зорилтот метр нь тооцооны боломжит загварууд дээрх таамаглал юм."],
        ['{0}: 3-D view', '{0}: 3D харагдац'],
        ['magnetic body {0} of the {1} ground survey', '{1} явган зураглалын соронзон биет {0}'],
        ['magnetic body {0} of the flown block {1}', 'агаарын зураглалын {1} блокийн соронзон биет {0}'],
        ["the design's collar in drill calculation {0}", 'өрөмдлөгийн тооцоо {0}-ийн төслийн амсар'],
        ['Surface samples: {0}', 'Гадаргын дээж: {0}'],
        ['Geology: {0}', 'Геологи: {0}'],
        // A unit whose polygons give its words differently (geology_map.DIFFERS): each wording
        // with the polygons giving it.
        // The ground's note of a view that may lay a magnetic grid on its ground, with the
        // satellite image or without one (interpretation_scene._ground_note).
        ["Ground: {0}, the raster the 2-D packages draw on, drawn as grey relief shaded by its slopes, with the satellite image laid on it (the owner's decision of 11 December 2026) and over it the magnetic grids the reader shows, each at its own opacity, the one reduced to the pole shown when the page opens (the owner's decision of 17 December 2026). The view draws model cells, measurements and mapped or designed vectors as they are; only the terrain (flat triangles between the heights of its grid), the surfaces of the shells and bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature desurvey) and the relief shading are interpolated, and nothing is smoothed; the satellite image, a picture, and the magnetic grids, data, are drawn pixel by pixel like the model cells. The satellite run's other layers, the mineral-system, zonation and deposit maps, the other magnetic grids and the IP grids, interpolated surfaces, and their outlines stay in their packages and QGIS projects.",
            "Газрын гадарга: {0}, 2D багцуудын зурдаг растер, налуугаараа сүүдэрлэсэн саарал рельефээр зурж, дээр нь хиймэл дагуулын зургийг (эзэмшигчийн 2026 оны 12-р сарын 11-ний шийдвэр), түүн дээр уншигчийн харуулсан соронзон торуудыг тус бүрийн тод байдлаар тавьсан бөгөөд хуудас нээгдэхэд туйлд шилжүүлсэн орны тор харагдана (эзэмшигчийн 2026 оны 12-р сарын 17-ны шийдвэр). Харагдац нь загварын нүд, хэмжилт, зураглагдсан буюу төлөвлөсөн векторуудыг байгаагаар нь зурна; зөвхөн рельеф (торынх нь өндрүүдийн хоорондох хавтгай гурвалжнууд), бүрхүүл ба биетийн гадаргуу (загварынх нь нүдний төвүүдийн хооронд шулуунаар), унжсан 2.5D ӨТ-ийн огтлолууд (ӨТ багцын зурдаг ёсоор загварынх нь нүдний төвүүдийн хооронд), цооногийн зам (хамгийн бага муруйлтын аргаар) ба рельефийн сүүдэрлэлт интерполяцлагдсан бөгөөд юу ч тэгшитгээгүй; дүрс зураг болох хиймэл дагуулын зураг ба өгөгдөл болох соронзон торуудыг загварын нүднүүдийн адил пиксел пикселээр нь зурна. Хиймэл дагуулын ажиллагааны бусад давхарга, ашигт малтмалын системийн, бүсчлэлийн ба ордын зураг, бусад соронзон тор ба ӨТ-ийн тор, интерполяцлагдсан гадаргууд ба тэдгээрийн хүрээ шугамууд өөрсдийн багц ба QGIS төсөлд үлдэнэ."],
        // As pages drawn before 17 December 2026 say it (interpretation.scene-reissue).
        ["Ground: {0}, the raster the 2-D packages draw on, drawn as grey relief shaded by its slopes, with the satellite image laid on it (the owner's decision of 11 December 2026) or, in its place, one of the magnetic grids (the owner's decision of 14 December 2026). The view draws model cells, measurements and mapped or designed vectors as they are; only the terrain (flat triangles between the heights of its grid), the surfaces of the shells and bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature desurvey) and the relief shading are interpolated, and nothing is smoothed; the satellite image, a picture, and the magnetic grids, data, are drawn pixel by pixel like the model cells. The satellite run's other layers, the mineral-system, zonation and deposit maps, the other magnetic grids and the IP grids, interpolated surfaces, and their outlines stay in their packages and QGIS projects.",
            "Газрын гадарга: {0}, 2D багцуудын зурдаг растер, налуугаараа сүүдэрлэсэн саарал рельефээр зурж, дээр нь хиймэл дагуулын зургийг (эзэмшигчийн 2026 оны 12-р сарын 11-ний шийдвэр) эсвэл түүний оронд соронзон торуудын нэгийг (эзэмшигчийн 2026 оны 12-р сарын 14-ний шийдвэр) тавьсан. Харагдац нь загварын нүд, хэмжилт, зураглагдсан буюу төлөвлөсөн векторуудыг байгаагаар нь зурна; зөвхөн рельеф (торынх нь өндрүүдийн хоорондох хавтгай гурвалжнууд), бүрхүүл ба биетийн гадаргуу (загварынх нь нүдний төвүүдийн хооронд шулуунаар), унжсан 2.5D ӨТ-ийн огтлолууд (ӨТ багцын зурдаг ёсоор загварынх нь нүдний төвүүдийн хооронд), цооногийн зам (хамгийн бага муруйлтын аргаар) ба рельефийн сүүдэрлэлт интерполяцлагдсан бөгөөд юу ч тэгшитгээгүй; дүрс зураг болох хиймэл дагуулын зураг ба өгөгдөл болох соронзон торуудыг загварын нүднүүдийн адил пиксел пикселээр нь зурна. Хиймэл дагуулын ажиллагааны бусад давхарга, ашигт малтмалын системийн, бүсчлэлийн ба ордын зураг, бусад соронзон тор ба ӨТ-ийн тор, интерполяцлагдсан гадаргууд ба тэдгээрийн хүрээ шугамууд өөрсдийн багц ба QGIS төсөлд үлдэнэ."],
        ["Ground: {0}, the raster the 2-D packages draw on, drawn as grey relief shaded by its slopes, with the magnetic grids the reader shows laid on it, each at its own opacity, the one reduced to the pole shown when the page opens (the owner's decision of 17 December 2026). The view draws model cells, measurements and mapped or designed vectors as they are; only the terrain (flat triangles between the heights of its grid), the surfaces of the shells and bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature desurvey) and the relief shading are interpolated, and nothing is smoothed; the magnetic grids, data, are drawn pixel by pixel like the model cells. The satellite, mineral-system, zonation and deposit maps, the other magnetic grids and the IP grids, interpolated surfaces, and their outlines stay in their packages and QGIS projects.",
            "Газрын гадарга: {0}, 2D багцуудын зурдаг растер, налуугаараа сүүдэрлэсэн саарал рельефээр зурж, дээр нь уншигчийн харуулсан соронзон торуудыг тус бүрийн тод байдлаар тавьсан бөгөөд хуудас нээгдэхэд туйлд шилжүүлсэн орны тор харагдана (эзэмшигчийн 2026 оны 12-р сарын 17-ны шийдвэр). Харагдац нь загварын нүд, хэмжилт, зураглагдсан буюу төлөвлөсөн векторуудыг байгаагаар нь зурна; зөвхөн рельеф (торынх нь өндрүүдийн хоорондох хавтгай гурвалжнууд), бүрхүүл ба биетийн гадаргуу (загварынх нь нүдний төвүүдийн хооронд шулуунаар), унжсан 2.5D ӨТ-ийн огтлолууд (ӨТ багцын зурдаг ёсоор загварынх нь нүдний төвүүдийн хооронд), цооногийн зам (хамгийн бага муруйлтын аргаар) ба рельефийн сүүдэрлэлт интерполяцлагдсан бөгөөд юу ч тэгшитгээгүй; өгөгдөл болох соронзон торуудыг загварын нүднүүдийн адил пиксел пикселээр нь зурна. Хиймэл дагуулын, ашигт малтмалын системийн, бүсчлэлийн ба ордын зураг, бусад соронзон тор ба ӨТ-ийн тор, интерполяцлагдсан гадаргууд ба тэдгээрийн хүрээ шугамууд өөрсдийн багц ба QGIS төсөлд үлдэнэ."],
        // As pages drawn before 17 December 2026 say it (interpretation.scene-reissue).
        ["Ground: {0}, the raster the 2-D packages draw on, drawn as grey relief shaded by its slopes, with one of the magnetic grids laid on it where the reader chooses one (the owner's decision of 14 December 2026). The view draws model cells, measurements and mapped or designed vectors as they are; only the terrain (flat triangles between the heights of its grid), the surfaces of the shells and bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature desurvey) and the relief shading are interpolated, and nothing is smoothed; the magnetic grids, data, are drawn pixel by pixel like the model cells. The satellite, mineral-system, zonation and deposit maps, the other magnetic grids and the IP grids, interpolated surfaces, and their outlines stay in their packages and QGIS projects.",
            "Газрын гадарга: {0}, 2D багцуудын зурдаг растер, налуугаараа сүүдэрлэсэн саарал рельефээр зурж, уншигч сонгосон үед дээр нь соронзон торуудын нэгийг тавьсан (эзэмшигчийн 2026 оны 12-р сарын 14-ний шийдвэр). Харагдац нь загварын нүд, хэмжилт, зураглагдсан буюу төлөвлөсөн векторуудыг байгаагаар нь зурна; зөвхөн рельеф (торынх нь өндрүүдийн хоорондох хавтгай гурвалжнууд), бүрхүүл ба биетийн гадаргуу (загварынх нь нүдний төвүүдийн хооронд шулуунаар), унжсан 2.5D ӨТ-ийн огтлолууд (ӨТ багцын зурдаг ёсоор загварынх нь нүдний төвүүдийн хооронд), цооногийн зам (хамгийн бага муруйлтын аргаар) ба рельефийн сүүдэрлэлт интерполяцлагдсан бөгөөд юу ч тэгшитгээгүй; өгөгдөл болох соронзон торуудыг загварын нүднүүдийн адил пиксел пикселээр нь зурна. Хиймэл дагуулын, ашигт малтмалын системийн, бүсчлэлийн ба ордын зураг, бусад соронзон тор ба ӨТ-ийн тор, интерполяцлагдсан гадаргууд ба тэдгээрийн хүрээ шугамууд өөрсдийн багц ба QGIS төсөлд үлдэнэ."],
        // The notes behind About on the magnetic grids under Ground
        // (interpretation_scene._magnetic_notes).
        ["Magnetic grids under Ground: those of run {0}, read and coloured as the magnetics package's licence sheets draw them, on the same colour scale, a merged cell the run marked inferred left blank. They are data, gridded from the readings or computed from that grid, not measurements at a point: each cell is drawn as a block of its colour, and the view quotes no value from them. Each is shown and hidden by its own tick under Ground.",
            "Газар хэсгийн соронзон торууд: {0} ажиллагааных, соронзон багцын тусгай зөвшөөрлийн хуудсууд зурдаг ёсоор уншиж, ижил өнгөний шкалаар будсан; ажиллагаа таамагласан гэж тэмдэглэсэн нэгтгэсэн нүдийг хоосон үлдээсэн. Эдгээр нь цэгийн хэмжилт биш, хэмжилтээс торлосон эсвэл тэр тороос тооцсон өгөгдөл: нүд бүрийг өнгөнийх нь блокоор зурах бөгөөд харагдац тэдгээрээс ямар ч утга иш татдаггүй. Тор бүрийг Газар хэсэгт өөрийн тэмдэглэгээгээр харуулж, нууна."],
        // As pages drawn before 17 December 2026 say it (interpretation.scene-reissue).
        ["Magnetic grids under Ground: those of run {0}, read and coloured as the magnetics package's licence sheets draw them, on the same colour scale, a merged cell the run marked inferred left blank. They are data, gridded from the readings or computed from that grid, not measurements at a point: each cell is drawn as a block of its colour, and the view quotes no value from them. Grey relief, under Ground, takes them off.",
            "Газар хэсгийн соронзон торууд: {0} ажиллагааных, соронзон багцын тусгай зөвшөөрлийн хуудсууд зурдаг ёсоор уншиж, ижил өнгөний шкалаар будсан; ажиллагаа таамагласан гэж тэмдэглэсэн нэгтгэсэн нүдийг хоосон үлдээсэн. Эдгээр нь цэгийн хэмжилт биш, хэмжилтээс торлосон эсвэл тэр тороос тооцсон өгөгдөл: нүд бүрийг өнгөнийх нь блокоор зурах бөгөөд харагдац тэдгээрээс ямар ч утга иш татдаггүй. Газар хэсгийн «Саарал рельеф» тэдгээрийг авна."],
        ["The grids of the view's other magnetics runs are not laid on the ground, the first run given that gridded a field being drawn: {0}.",
            "Харагдацын бусад соронзон ажиллагааны торуудыг газар дээр тавиагүй; талбай торлосон анхны өгөгдсөн ажиллагааг зурсан: {0}."],
        // A magnetic grid's notes in its legend, as its sheet gives them
        // (magnetic_fields.licence_grid, interpretation.prediction_note).
        ['Taken from the equivalent-source model on the terrain draped {0} m above the smoothed DEM.',
            'Тэгшитгэсэн өндрийн загвараас {0} m дээш газрын хэлбэрийг дагасан гадарга дээр эквивалент эх үүсвэрийн загвараас авсан.'],
        ['Taken from the equivalent-source model on the terrain draped {0} m above the smoothed DEM (the median clearance).',
            'Тэгшитгэсэн өндрийн загвараас {0} m (зайн медиан) дээш газрын хэлбэрийг дагасан гадарга дээр эквивалент эх үүсвэрийн загвараас авсан.'],
        ['A Fourier operator on the field predicted on the terrain draped {0} m above the smoothed DEM, taken as level.',
            'Тэгшитгэсэн өндрийн загвараас {0} m дээш газрын хэлбэрийг дагасан гадарга дээр тооцсон оронд хэрэглэсэн Фурьегийн оператор; гадаргыг хэвтээ гэж үзсэн.'],
        ['A Fourier operator on the field predicted on the terrain draped {0} m above the smoothed DEM (the median clearance), taken as level.',
            'Тэгшитгэсэн өндрийн загвараас {0} m (зайн медиан) дээш газрын хэлбэрийг дагасан гадарга дээр тооцсон оронд хэрэглэсэн Фурьегийн оператор; гадаргыг хэвтээ гэж үзсэн.'],
        ['Predicted at a constant {0} m elevation, above every reading, so the lower readings are in effect upward-continued.',
            'Бүх хэмжилтээс дээш {0} m тогтмол өндөрт тооцсон тул доод хэмжилтүүд үнэндээ дээш үргэлжлүүлэгдсэн.'],
        ["Cells more than {0} m from any reading ({1} ha of {2} ha) are left blank, as on the run's sheets; the GeoTIFF keeps their values.",
            'Аль ч хэмжилтээс {0} m-ээс илүү зайтай нүднүүдийг ({2} ha-гийн {1} ha) ажиллагааны хуудсууд дээрх шиг хоосон үлдээсэн; GeoTIFF тэдгээрийн утгыг хадгална.'],
        ["Cells more than {0} m from any reading ({1} ha) are left blank, as on the run's sheets; the GeoTIFF keeps their values.",
            'Аль ч хэмжилтээс {0} m-ээс илүү зайтай нүднүүдийг ({1} ha) ажиллагааны хуудсууд дээрх шиг хоосон үлдээсэн; GeoTIFF тэдгээрийн утгыг хадгална.'],
        ['Reduced to the pole at the IGRF-14 inclination of {0} degrees, assuming magnetisation induced along the present field.',
            'IGRF-14-ийн {0} градусын налалтаар туйлд шилжүүлсэн; соронзлолыг одоогийн орны дагуу индукцлэгдсэн гэж үзсэн.'],
        ["{0} of {1} anomaly picks have a dominant low where induced magnetisation of a body more magnetic than its surroundings gives a dominant high: remanence opposed to the present field, a body less magnetic than its surroundings, or a lobe cut off or overlapped by a neighbour's.",
            '{1} гажлын сонголтын {0} нь орчноосоо илүү соронзлог биеийн индукцийн соронзлол давамгай өндөр утга өгөх газарт давамгай нам утгатай: одоогийн оронд эсрэг чиглэсэн үлдэгдэл соронзлол, орчноосоо сул соронзлог бие, эсвэл захаараа тасарсан буюу хөрш гажилтай давхацсан хэсэг байж болно.'],
        ['The grid is {0} by {1} cells; the view draws every {2}th cell of it, never blended.',
            'Тор нь {0} × {1} нүдтэй; харагдац түүний {2} дахь нүд бүрийг холилгүйгээр зурна.'],
        ['name differs between its polygons: {0}', 'нэр нь олон өнцөгтүүддээ ялгаатай: {0}'],
        ['age differs between its polygons: {0}', 'нас нь олон өнцөгтүүддээ ялгаатай: {0}'],
        ['description differs between its polygons: {0}', 'тайлбар нь олон өнцөгтүүддээ ялгаатай: {0}'],
        ['{0} designed no hole; no proposed hole of it is drawn.', '{0} цооног зураг төсөлдөөгүй; түүний санал болгосон цооног зураагүй.'],
        ['{0} designed no hole; no proposed hole of it is drawn, only its programme trenches ({1}).', '{0} цооног зураг төсөлдөөгүй; түүний санал болгосон цооног зураагүй, зөвхөн хөтөлбөрийн сувгуудыг нь ({1}) зурсан.'],
        ['{0}: no designed hole is a resource or exploration hole by {1}; no proposed hole of it is drawn.', '{0}: {1}-ийн дүнгээр зураг төсөлдсөн цооногуудын аль нь ч нөөцийн эсвэл хайгуулын цооног биш; түүний санал болгосон цооног зураагүй.'],
        ['{0} at most {1}', '{0} ≤ {1}'],
        ["pXRF ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence ({1} ppm).",
            'pXRF ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн гажлын босгоос дээш ({1} ppm).'],
        ["pXRF ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence (none drawn).",
            'pXRF ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн гажлын босгоос дээш (тогтоогоогүй).'],
        ["laboratory ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence ({1} ppm).",
            'лаборатори ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн гажлын босгоос дээш ({1} ppm).'],
        ["laboratory ({0}); the population's own stretch. Grey: below detection. Larger: above the population's fence (none drawn).",
            'лаборатори ({0}); түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн гажлын босгоос дээш (тогтоогоогүй).'],
        ["{0}; the population's own stretch. Grey: below detection. Larger: above the population's fence ({1} ppm).",
            '{0}; түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн гажлын босгоос дээш ({1} ppm).'],
        ["{0}; the population's own stretch. Grey: below detection. Larger: above the population's fence (none drawn).",
            '{0}; түүврийн өөрийн сунгалт. Саарал: илрүүлэх хязгаараас доош. Томоор: түүврийн гажлын босгоос дээш (тогтоогоогүй).'],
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
        ['Deposit-hypothesis bodies not drawn, since no run of the view holds their model: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь харагдацын аль ч ажиллагаа тэдгээрийн загварыг агуулдаггүй: {0}.'],
        ['Deposit-hypothesis bodies not drawn, since their model could not be read: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь тэдгээрийн загварыг уншиж чадсангүй: {0}.'],
        ['Deposit-hypothesis bodies not drawn, since their model now draws other ground than the run scored: {0}.',
            'Ордын таамаглалын биетүүдийг зураагүй, учир нь тэдгээрийн загвар одоо ажиллагааны үнэлснээс өөр газрыг зурж байна: {0}.'],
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
        ["How certain each body is: for a shell whose model holds its sensitivity ensemble, nine deterministic inversions with the readings' errors and the regularisation length scaled (not a posterior), the certain core is the model cells every member puts at or above the shell's level and the widest extent the cells any member does, taken from the members' least and greatest value in each cell exactly as the shell's own cells are: the same lattice and depth of investigation, the model as inverted, nothing smoothed. Each is a layer of its own beside its shell, hidden when the page opens, one tick away, and drawn faint, at {0} of the opacity of bodies and shells, so the shell reads first. Each shell's details give the share of its volume every member holds and the mean share of members agreeing, counted on the model's cells.",
            "Биет бүр хэр тодорхой вэ: загвар нь мэдрэмжийн ансамблиа агуулсан бүрхүүлийн хувьд, хэмжилтийн алдаа ба регуляризацын уртыг масштаблан хийсэн есөн детерминист урвуу бодлого (постериор биш), тодорхой цөм нь ансамблийн бүх гишүүн бүрхүүлийн түвшинд буюу түүнээс дээш гаргасан загварын нүднүүд, хамгийн өргөн хүрээ нь аль нэг гишүүн гаргасан нүднүүд бөгөөд нүд бүрт гишүүдийн хамгийн бага ба хамгийн их утгаас бүрхүүлийн өөрийн нүднүүдийн адилаар яг авна: ижил тор ба судалгааны гүн, урвуу бодлогын гаргасан загвар, юу ч тэгшитгээгүй. Тус бүр нь бүрхүүлийнхээ хажууд тусдаа давхарга бөгөөд хуудас нээгдэхэд нуугдсан байх ба нэг товшилтоор асах бөгөөд биет ба бүрхүүлийн тод байдлын {0}-ээр бүдгээр зурагдана, ингэснээр бүрхүүл өөрөө эхэлж уншигдана. Бүрхүүл бүрийн дэлгэрэнгүйд эзлэхүүнийх нь бүх гишүүний агуулдаг хувь ба санал нийлж буй гишүүдийн дундаж хувийг загварын нүдээр тоолж өгнө."],
        ["Shells and bodies: every magnetic and IP shell, at every level its run drew, and every certain core, widest extent, coincidence volume and deposit-hypothesis body is drawn as the surface where its model's values as inverted cross its level, the values taken to change in a straight line from one cell's centre to the next and nothing smoothed (the owner's decision of 10 December 2026). So the surface holds exactly the centres of the cells whose value reaches the level, and each piece of those cells, joined through their faces, is a surface of its own. Show bodies as blocks, under Display, draws each as those cells instead, the outer faces of each cell held whole. A model's cells inside the depth of investigation its own inversion judged are drawn at the opacity of bodies and shells; those beyond it, which the model holds but the readings constrain too weakly to draw as a body, at {0} of it. Each shell's details give the share of its cells inside the depth of investigation and the index it was judged by.",
            "Бүрхүүл ба биетүүд: соронзон ба ӨТ-ийн бүрхүүл бүрийг ажиллагааных нь зурсан түвшин бүрт, мөн тодорхой цөм, хамгийн өргөн хүрээ, давхцлын эзлэхүүн ба ордын таамаглалын биет бүрийг загварынх нь урвуу бодлогын гаргасан утгууд түвшинг нь давах гадаргуугаар зурна: утгыг нэг нүдний төвөөс дараагийнх хүртэл шулуунаар өөрчлөгдөнө гэж авсан бөгөөд юу ч тэгшитгээгүй (эзэмшигчийн 2026 оны 12-р сарын 10-ны шийдвэр). Тиймээс гадаргуу нь утга нь түвшинд хүрсэн нүднүүдийн төвүүдийг яг агуулах бөгөөд тэдгээр нүднүүдийн талаараа нийлсэн хэсэг бүр тусдаа гадаргуу болно. Харагдац хэсгийн «Биетүүдийг блокоор харуулах» нь оронд нь тэдгээр нүднүүдийг, нүд бүрийн гадна талуудыг бүтнээр нь зурна. Урвуу бодлого нь өөрөө үнэлсэн судалгааны гүн доторх загварын нүднүүдийг биет ба бүрхүүлийн тод байдлаар зурна; түүнээс цаашх, загвар агуулдаг боловч хэмжилт биет болгон зурахуйц хангалттай тодорхойлдоггүй нүднүүдийг түүний {0}-ээр зурна. Бүрхүүл бүрийн дэлгэрэнгүйд судалгааны гүн доторх нүднүүдийн хувь ба үнэлсэн индексийг өгнө."],
        // The About notes of a hung IP section and of a joint 3-D IP model's shells; the one after
        // them, both in one, is a page's written before 14 December 2026.
        ["A 2.5-D IP section hangs below its line from the view's terrain, drawn as the IP package draws the line's page (the owner's decision of 14 December 2026): interpolated between cell centres for display (bilinear in a 2.5-D model, trilinear in a 3-D one; resistivity in log10), each column's uppermost cell drawn up to the ground; the values are the model's cells'. The stretch is computed inside the DOI alone, and below the DOI line the cells are drawn on it in full colour: a strong colour there is the reference model's and the smoothing's, not the readings'. Depth of investigation (thin black line): each quantity judged by its run's index (the reference-model pair where the run found it usable, else the sensitivity index) at or below the run's threshold; the base of the deepest such cell at each electrode, running median over the stations within 100 m either side. Dashed line on the chargeability: the run's chargeable threshold, drawn where the chargeability above the DOI line reaches it. Ground holding no model is left clear, where the package hatches it.",
            "2.5D ӨТ-ийн огтлол шугамынхаа доор харагдацын рельефээс унжих бөгөөд ӨТ багц шугамын хуудсаа зурдаг ёсоор зурсан (эзэмшигчийн 2026 оны 12-р сарын 14-ний шийдвэр): дүрслэлийн зорилгоор нүднүүдийн төвүүдийн хооронд интерполяцласан (2.5D загварт хоёр шугаман, 3D загварт гурван шугаман; хувийн эсэргүүцлийг log10-оор), багана бүрийн хамгийн дээд нүдийг газрын гадарга хүртэл зурсан; утгууд нь загварын нүднүүдийнх. Сунгалтыг зөвхөн судалгааны гүн дотор тооцсон бөгөөд судалгааны гүний шугамаас доош нүднүүдийг мөн түүгээр бүтэн өнгөөр зурна: тэнд харагдах хүчтэй өнгө нь хэмжилтийнх биш, жишиг загвар ба тэгшитгэлийнх. Судалгааны гүн (нарийн хар шугам): хэмжигдэхүүн бүрийг ажиллагааныхаа индексээр (ажиллагаа ашиглах боломжтой гэж үзсэн бол жишиг загварын хос, үгүй бол мэдрэмжийн индекс) ажиллагааны босго буюу түүнээс бага байхаар үнэлсэн; электрод бүр дээрх ийм хамгийн гүн нүдний ул, хоёр талдаа 100 m доторх цэгүүдийн гулсах медиан. Цэнэглэгдэх чадвар дээрх тасархай шугам: ажиллагааны цэнэглэгдэх босго, судалгааны гүний шугамаас дээших цэнэглэгдэх чадвар түүнд хүрсэн газарт зурсан. Загваргүй газрыг багц налуу зураасаар тэмдэглэдэг бол энд өнгөгүй үлдээсэн."],
        ["Shells are the levels each run drew. A joint 3-D IP model draws its chargeability shells and, apart from them, its conductors: conductivity (1000 divided by the resistivity, in mS/m) at or above its 90th and 97th percentiles over the ground every line speaks for, a line inverted for resistivity only included, judged by the resistivity's depth of investigation; and its resistors, the resistivity in ohm m at or above its own 90th and 97th percentiles over the same ground, judged the same way; silicification and quartz veining can read resistive. Conductors and resistors are context, not deposit candidates. Where a run records them, conductivity and resistivity levels are on a logarithmic scale, and a cell the inversion held at a bound it was given (a resistivity floor or ceiling, the chargeability ceiling) is unknown and inside no shell.",
            "Бүрхүүлүүд нь ажиллагаа бүрийн зурсан түвшнүүд. Хамтарсан 3D ӨТ загвар нь цэнэглэгдэх чадварын бүрхүүлүүдээ, тэдгээрээс тусад нь дамжуулагчаа зурна: цахилгаан дамжуулалт (1000-ыг хувийн эсэргүүцэлд хуваасан, mS/m) шугам бүрийн хамаарах газар дээрх 90 ба 97-р перцентилээс дээш, зөвхөн эсэргүүцлээр урвуу бодсон шугамыг оролцуулан, эсэргүүцлийн судалгааны гүнээр үнэлсэн; мөн эсэргүүцэл ихтэй хэсгээ, ижил газар дээрх өөрийн 90 ба 97-р перцентилээс дээш ohm m-ийн хувийн эсэргүүцэл, ижил аргаар үнэлсэн; цахиуржилт ба кварцын судал эсэргүүцэл ихтэй харагдаж болно. Дамжуулагч ба эсэргүүцэл ихтэй хэсгүүд нь орчны мэдээлэл бөгөөд ордын нэр дэвшигч биш. Ажиллагаа бүртгэсэн бол дамжуулалт ба эсэргүүцлийн түвшнүүд логарифм шкалаар, урвуу бодлого өгөгдсөн хязгаарт тогтоосон нүд (эсэргүүцлийн доод буюу дээд хязгаар, цэнэглэгдэх чадварын дээд хязгаар) үл мэдэгдэх бөгөөд аль ч бүрхүүлд орохгүй."],
        ["A 2.5-D IP section hangs below its line from the view's terrain in its shells' colours, as its model's own cells: each cell a flat block of its value's colour, the cells beyond its run's depth of investigation faint, at {0} of the opacity, and a black line stepping along the boundary of the cells inside it, the cells the deposit evidence reads as resolved. Shells are the levels each run drew. A joint 3-D IP model draws its chargeability shells and, apart from them, its conductors: conductivity (1000 divided by the resistivity, in mS/m) at or above its 90th and 97th percentiles over the ground every line speaks for, a line inverted for resistivity only included, judged by the resistivity's depth of investigation; and its resistors, the resistivity in ohm m at or above its own 90th and 97th percentiles over the same ground, judged the same way; silicification and quartz veining can read resistive. Conductors and resistors are context, not deposit candidates. Where a run records them, conductivity and resistivity levels are on a logarithmic scale, and a cell the inversion held at a bound it was given (a resistivity floor or ceiling, the chargeability ceiling) is unknown and inside no shell.",
            "2.5D ӨТ-ийн огтлол шугамынхаа доор харагдацын рельефээс бүрхүүлүүдийнхээ өнгөөр, загварынхаа өөрийн нүднүүдээр унжина: нүд бүр утгынхаа өнгөтэй хавтгай блок, ажиллагааных нь судалгааны гүнээс цаашх нүднүүд тод байдлын {0}-ээр бүдэг, хар шугам нь гүн доторх нүднүүдийн заагаар шатлан явна; эдгээр нь ордын нотолгоо тодорхойлогдсон гэж уншдаг нүднүүд юм. Бүрхүүлүүд нь ажиллагаа бүрийн зурсан түвшнүүд. Хамтарсан 3D ӨТ загвар нь цэнэглэгдэх чадварын бүрхүүлүүдээ, тэдгээрээс тусад нь дамжуулагчаа зурна: цахилгаан дамжуулалт (1000-ыг хувийн эсэргүүцэлд хуваасан, mS/m) шугам бүрийн хамаарах газар дээрх 90 ба 97-р перцентилээс дээш, зөвхөн эсэргүүцлээр урвуу бодсон шугамыг оролцуулан, эсэргүүцлийн судалгааны гүнээр үнэлсэн; мөн эсэргүүцэл ихтэй хэсгээ, ижил газар дээрх өөрийн 90 ба 97-р перцентилээс дээш ohm m-ийн хувийн эсэргүүцэл, ижил аргаар үнэлсэн; цахиуржилт ба кварцын судал эсэргүүцэл ихтэй харагдаж болно. Дамжуулагч ба эсэргүүцэл ихтэй хэсгүүд нь орчны мэдээлэл бөгөөд ордын нэр дэвшигч биш. Ажиллагаа бүртгэсэн бол дамжуулалт ба эсэргүүцлийн түвшнүүд логарифм шкалаар, урвуу бодлого өгөгдсөн хязгаарт тогтоосон нүд (эсэргүүцлийн доод буюу дээд хязгаар, цэнэглэгдэх чадварын дээд хязгаар) үл мэдэгдэх бөгөөд аль ч бүрхүүлд орохгүй."],
        ["Colours follow the shared colour standard {0}: every shell is coloured by its value on one fixed logarithmic scale for the whole view (susceptibility and magnetisation amplitude, striped, on the geophysics rainbow from 0.00001 to 0.1 SI; chargeability on plasma from 1 to 100 mV/V; resistivity, and a conductor by its resistivity, on viridis from 1 to 100,000 ohm m), in the lightness and strength of colour the deposit bodies share, and so is every IP section, unless Stretch each section, in the legend, draws each on its own stretch in its palette's full colour; magnetic sections and slices the geophysics rainbow, and every concentration, the core pXRF classes too, YlOrRd.",
            "Өнгө нь нийтлэг өнгөний стандарт {0}-ийг мөрдөнө: бүрхүүл бүрийг утгаар нь бүх харагдацад нэг тогтмол логарифм шкалаар будна (соронзон мэдрэмж ба соронзлолын далайц, судалтай, — геофизикийн солонгон дээр 0.00001-ээс 0.1 SI хүртэл; цэнэглэгдэх чадвар — plasma дээр 1-ээс 100 mV/V хүртэл; хувийн цахилгаан эсэргүүцэл, мөн дамжуулагчийг эсэргүүцлээр нь — viridis дээр 1-ээс 100,000 ohm m хүртэл), ордын биетүүдийн нийтлэг гэрэлтэлт ба өнгөний ханалтаар; ӨТ-ийн зүсэлт бүрийг мөн ийм шкалаар ийм өнгөөр будна, харин тэмдэглэгээн дэх «Зүсэлт бүрийг өөрийн сунгалтаар» сонголт зүсэлт бүрийг өөрийн сунгалтаар палитрын бүрэн өнгөөр зурна; соронзон зүсэлт ба хэвтээ зүсэлт — геофизикийн солонго, бүх агуулга, цөмийн pXRF ангиуд мөн — YlOrRd."],
        ["Ground: {0}, the raster the 2-D packages draw on, drawn as grey relief shaded by its slopes, with the satellite image laid on it (the owner's decision of 11 December 2026). The view draws model cells, measurements and mapped or designed vectors as they are; only the terrain (flat triangles between the heights of its grid), the surfaces of the shells and bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature desurvey) and the relief shading are interpolated, and nothing is smoothed; the satellite image, a picture, is drawn pixel by pixel like the model cells. The satellite run's other layers, the mineral-system, zonation and deposit maps and the magnetic and IP grids, interpolated surfaces, and their outlines stay in their packages and QGIS projects.",
            "Газрын гадарга: {0}, 2D багцуудын зурдаг растер, налуугаараа сүүдэрлэсэн саарал рельефээр зурж, дээр нь хиймэл дагуулын зургийг тавьсан (эзэмшигчийн 2026 оны 12-р сарын 11-ний шийдвэр). Харагдац нь загварын нүд, хэмжилт, зураглагдсан буюу төлөвлөсөн векторуудыг байгаагаар нь зурна; зөвхөн рельеф (торынх нь өндрүүдийн хоорондох хавтгай гурвалжнууд), бүрхүүл ба биетийн гадаргуу (загварынх нь нүдний төвүүдийн хооронд шулуунаар), унжсан 2.5D ӨТ-ийн огтлолууд (ӨТ багцын зурдаг ёсоор загварынх нь нүдний төвүүдийн хооронд), цооногийн зам (хамгийн бага муруйлтын аргаар) ба рельефийн сүүдэрлэлт интерполяцлагдсан бөгөөд юу ч тэгшитгээгүй; дүрс зураг болох хиймэл дагуулын зургийг загварын нүднүүдийн адил пиксел пикселээр нь зурна. Хиймэл дагуулын ажиллагааны бусад давхарга, ашигт малтмалын системийн, бүсчлэлийн ба ордын зураг, соронзон ба ӨТ-ийн тор, интерполяцлагдсан гадаргууд ба тэдгээрийн хүрээ шугамууд өөрсдийн багц ба QGIS төсөлд үлдэнэ."],
        ["Satellite image: the Sentinel-2 natural colour of {0}, scene {1} of run {2}, the run's scene whose ground is clearest over the licence, which the packages draw beneath their maps too: surface reflectance in bands B4, B3 and B2, each shown from 0 to {3} with one sRGB gamma, so the colours stay natural, on cells of {4} m. It is a picture of the ground, not data: nothing the view quotes is read from it. Satellite image (Sentinel-2 natural colour), under Ground, shows and hides it.",
            "Хиймэл дагуулын зураг: {2} ажиллагааны {1} сцены {0}-ны Sentinel-2 байгалийн өнгө; ажиллагааны сцен дотроос тусгай зөвшөөрлийн талбай дээр газар нь хамгийн цэвэр харагдах нь бөгөөд багцууд ч зурагнуудынхаа доор үүнийг зурдаг: B4, B3, B2 сувгийн гадаргын ойлт, тус бүрийг 0-ээс {3} хүртэл нэг sRGB гаммаар харуулсан тул өнгө нь байгалийн хэвээр, {4} m-ийн нүдээр. Энэ нь газрын дүрс зураг бөгөөд өгөгдөл биш: харагдацын иш татдаг ямар ч тоог түүнээс уншдаггүй. Газар хэсгийн «Хиймэл дагуулын зураг (Sentinel-2 байгалийн өнгө)» нь түүнийг харуулж, нууна."],
        ['Sentinel-2 natural colour, {0}', 'Sentinel-2 байгалийн өнгө, {0}'],
        ['Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 to {0} with one sRGB gamma, so the colours stay natural. A picture of the ground, not data.',
            'Sentinel-2 L2A гадаргын ойлт, B4, B3, B2 сувгууд, тус бүрийг 0-ээс {0} хүртэл нэг sRGB гаммаар харуулсан тул өнгө нь байгалийн хэвээр. Газрын дүрс зураг, өгөгдөл биш.'],
        ['Contains modified Copernicus Sentinel data {0}', 'Өөрчилсөн Copernicus Sentinel өгөгдөл агуулсан, {0}'],
        // The ground's note of a view given no satellite run, which lays no image on its ground.
        ["Ground: {0}, the raster the 2-D packages draw on, drawn as grey relief shaded by its slopes, with no image laid on it (the owner's decision of 9 December 2026). The view draws model cells, measurements and mapped or designed vectors as they are; only the terrain (flat triangles between the heights of its grid), the surfaces of the shells and bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature desurvey) and the relief shading are interpolated, and nothing is smoothed. The satellite, mineral-system, zonation and deposit maps and the magnetic and IP grids, interpolated surfaces, and their outlines stay in their packages and QGIS projects.",
            "Газрын гадарга: {0}, 2D багцуудын зурдаг растер, налуугаараа сүүдэрлэсэн саарал рельефээр, дээр нь ямар ч зураг тавилгүй зурсан (эзэмшигчийн 2026 оны 12-р сарын 9-ний шийдвэр). Харагдац нь загварын нүд, хэмжилт, зураглагдсан буюу төлөвлөсөн векторуудыг байгаагаар нь зурна; зөвхөн рельеф (торынх нь өндрүүдийн хоорондох хавтгай гурвалжнууд), бүрхүүл ба биетийн гадаргуу (загварынх нь нүдний төвүүдийн хооронд шулуунаар), унжсан 2.5D ӨТ-ийн огтлолууд (ӨТ багцын зурдаг ёсоор загварынх нь нүдний төвүүдийн хооронд), цооногийн зам (хамгийн бага муруйлтын аргаар) ба рельефийн сүүдэрлэлт интерполяцлагдсан бөгөөд юу ч тэгшитгээгүй. Хиймэл дагуулын, ашигт малтмалын системийн, бүсчлэлийн ба ордын зураг, соронзон ба ӨТ-ийн тор, интерполяцлагдсан гадаргууд ба тэдгээрийн хүрээ шугамууд өөрсдийн багц ба QGIS төсөлд үлдэнэ."],
        // A hung IP section's notes (licence_scene.section_layers), each on its quantity's fixed
        // scale and on its line's own stretch: drawn as the IP package draws it; the legend's key
        // of marks says what its two lines are.
        ["On the fixed scale its quantity's shells are drawn on ({0}). Interpolated between cell centres for display (bilinear in a 2.5-D model, trilinear in a 3-D one; resistivity in log10), each column's uppermost cell drawn up to the ground; the values are the model's cells'. The stretch is computed inside the DOI alone, and below the DOI line the cells are drawn on it in full colour: a strong colour there is the reference model's and the smoothing's, not the readings'. Depth of investigation: each quantity judged by its run's index (the reference-model pair where the run found it usable, else the sensitivity index) at or below the run's threshold; the base of the deepest such cell at each electrode, running median over the stations within 100 m either side. Dashed contour: the run's chargeable threshold, drawn where the chargeability above the DOI line reaches it. Ground holding no model is left clear (the IP package hatches it).",
            "Хэмжигдэхүүнийхээ бүрхүүлүүдийг зурсан тогтмол шкалаар ({0}). Дүрслэлийн зорилгоор нүднүүдийн төвүүдийн хооронд интерполяцласан (2.5D загварт хоёр шугаман, 3D загварт гурван шугаман; хувийн эсэргүүцлийг log10-оор), багана бүрийн хамгийн дээд нүдийг газрын гадарга хүртэл зурсан; утгууд нь загварын нүднүүдийнх. Сунгалтыг зөвхөн судалгааны гүн дотор тооцсон бөгөөд судалгааны гүний шугамаас доош нүднүүдийг мөн түүгээр бүтэн өнгөөр зурна: тэнд харагдах хүчтэй өнгө нь хэмжилтийнх биш, жишиг загвар ба тэгшитгэлийнх. Судалгааны гүн: хэмжигдэхүүн бүрийг ажиллагааныхаа индексээр (ажиллагаа ашиглах боломжтой гэж үзсэн бол жишиг загварын хос, үгүй бол мэдрэмжийн индекс) ажиллагааны босго буюу түүнээс бага байхаар үнэлсэн; электрод бүр дээрх ийм хамгийн гүн нүдний ул, хоёр талдаа 100 m доторх цэгүүдийн гулсах медиан. Тасархай контур: ажиллагааны цэнэглэгдэх босго, судалгааны гүний шугамаас дээших цэнэглэгдэх чадвар түүнд хүрсэн газарт зурсан. Загваргүй газрыг өнгөгүй үлдээсэн (ӨТ багц үүнийг налуу зураасаар тэмдэглэдэг)."],
        ["Each line on its own 2nd-98th percentile stretch ({0}). Interpolated between cell centres for display (bilinear in a 2.5-D model, trilinear in a 3-D one; resistivity in log10), each column's uppermost cell drawn up to the ground; the values are the model's cells'. The stretch is computed inside the DOI alone, and below the DOI line the cells are drawn on it in full colour: a strong colour there is the reference model's and the smoothing's, not the readings'. Depth of investigation: each quantity judged by its run's index (the reference-model pair where the run found it usable, else the sensitivity index) at or below the run's threshold; the base of the deepest such cell at each electrode, running median over the stations within 100 m either side. Dashed contour: the run's chargeable threshold, drawn where the chargeability above the DOI line reaches it. Ground holding no model is left clear (the IP package hatches it).",
            "Шугам бүр өөрийн 2–98-р перцентилийн сунгалттай ({0}). Дүрслэлийн зорилгоор нүднүүдийн төвүүдийн хооронд интерполяцласан (2.5D загварт хоёр шугаман, 3D загварт гурван шугаман; хувийн эсэргүүцлийг log10-оор), багана бүрийн хамгийн дээд нүдийг газрын гадарга хүртэл зурсан; утгууд нь загварын нүднүүдийнх. Сунгалтыг зөвхөн судалгааны гүн дотор тооцсон бөгөөд судалгааны гүний шугамаас доош нүднүүдийг мөн түүгээр бүтэн өнгөөр зурна: тэнд харагдах хүчтэй өнгө нь хэмжилтийнх биш, жишиг загвар ба тэгшитгэлийнх. Судалгааны гүн: хэмжигдэхүүн бүрийг ажиллагааныхаа индексээр (ажиллагаа ашиглах боломжтой гэж үзсэн бол жишиг загварын хос, үгүй бол мэдрэмжийн индекс) ажиллагааны босго буюу түүнээс бага байхаар үнэлсэн; электрод бүр дээрх ийм хамгийн гүн нүдний ул, хоёр талдаа 100 m доторх цэгүүдийн гулсах медиан. Тасархай контур: ажиллагааны цэнэглэгдэх босго, судалгааны гүний шугамаас дээших цэнэглэгдэх чадвар түүнд хүрсэн газарт зурсан. Загваргүй газрыг өнгөгүй үлдээсэн (ӨТ багц үүнийг налуу зураасаар тэмдэглэдэг)."],
        ["On the fixed scale its quantity's shells are drawn on ({0}). Interpolated between cell centres for display (bilinear in a 2.5-D model, trilinear in a 3-D one; resistivity in log10), each column's uppermost cell drawn up to the ground; the values are the model's cells'. The stretch is computed inside the DOI alone, and below the DOI line the cells are drawn on it in full colour: a strong colour there is the reference model's and the smoothing's, not the readings'. Depth of investigation: each quantity judged by its run's index (the reference-model pair where the run found it usable, else the sensitivity index) at or below the run's threshold; the base of the deepest such cell at each electrode, running median over the stations within 100 m either side. Ground holding no model is left clear (the IP package hatches it).",
            "Хэмжигдэхүүнийхээ бүрхүүлүүдийг зурсан тогтмол шкалаар ({0}). Дүрслэлийн зорилгоор нүднүүдийн төвүүдийн хооронд интерполяцласан (2.5D загварт хоёр шугаман, 3D загварт гурван шугаман; хувийн эсэргүүцлийг log10-оор), багана бүрийн хамгийн дээд нүдийг газрын гадарга хүртэл зурсан; утгууд нь загварын нүднүүдийнх. Сунгалтыг зөвхөн судалгааны гүн дотор тооцсон бөгөөд судалгааны гүний шугамаас доош нүднүүдийг мөн түүгээр бүтэн өнгөөр зурна: тэнд харагдах хүчтэй өнгө нь хэмжилтийнх биш, жишиг загвар ба тэгшитгэлийнх. Судалгааны гүн: хэмжигдэхүүн бүрийг ажиллагааныхаа индексээр (ажиллагаа ашиглах боломжтой гэж үзсэн бол жишиг загварын хос, үгүй бол мэдрэмжийн индекс) ажиллагааны босго буюу түүнээс бага байхаар үнэлсэн; электрод бүр дээрх ийм хамгийн гүн нүдний ул, хоёр талдаа 100 m доторх цэгүүдийн гулсах медиан. Загваргүй газрыг өнгөгүй үлдээсэн (ӨТ багц үүнийг налуу зураасаар тэмдэглэдэг)."],
        ["Each line on its own 2nd-98th percentile stretch ({0}). Interpolated between cell centres for display (bilinear in a 2.5-D model, trilinear in a 3-D one; resistivity in log10), each column's uppermost cell drawn up to the ground; the values are the model's cells'. The stretch is computed inside the DOI alone, and below the DOI line the cells are drawn on it in full colour: a strong colour there is the reference model's and the smoothing's, not the readings'. Depth of investigation: each quantity judged by its run's index (the reference-model pair where the run found it usable, else the sensitivity index) at or below the run's threshold; the base of the deepest such cell at each electrode, running median over the stations within 100 m either side. Ground holding no model is left clear (the IP package hatches it).",
            "Шугам бүр өөрийн 2–98-р перцентилийн сунгалттай ({0}). Дүрслэлийн зорилгоор нүднүүдийн төвүүдийн хооронд интерполяцласан (2.5D загварт хоёр шугаман, 3D загварт гурван шугаман; хувийн эсэргүүцлийг log10-оор), багана бүрийн хамгийн дээд нүдийг газрын гадарга хүртэл зурсан; утгууд нь загварын нүднүүдийнх. Сунгалтыг зөвхөн судалгааны гүн дотор тооцсон бөгөөд судалгааны гүний шугамаас доош нүднүүдийг мөн түүгээр бүтэн өнгөөр зурна: тэнд харагдах хүчтэй өнгө нь хэмжилтийнх биш, жишиг загвар ба тэгшитгэлийнх. Судалгааны гүн: хэмжигдэхүүн бүрийг ажиллагааныхаа индексээр (ажиллагаа ашиглах боломжтой гэж үзсэн бол жишиг загварын хос, үгүй бол мэдрэмжийн индекс) ажиллагааны босго буюу түүнээс бага байхаар үнэлсэн; электрод бүр дээрх ийм хамгийн гүн нүдний ул, хоёр талдаа 100 m доторх цэгүүдийн гулсах медиан. Загваргүй газрыг өнгөгүй үлдээсэн (ӨТ багц үүнийг налуу зураасаар тэмдэглэдэг)."],
        // The notes of a section on a page written from 10 to 13 December 2026, drawn as its
        // model's cells, and the two after them of one written before 10 December 2026, which
        // said what its faint cells and black line meant, for such a page drawn by this viewer
        // (view_frames.with_viewer).
        ["On the fixed scale its quantity's shells are drawn on ({0}). Each cell is a flat block of its own value's colour.",
            "Хэмжигдэхүүнийхээ бүрхүүлүүдийг зурсан тогтмол шкалаар ({0}). Нүд бүр өөрийн утгын өнгөтэй хавтгай блок."],
        ["Each line on its own 2nd-98th percentile stretch ({0}). Each cell is a flat block of its own value's colour.",
            "Шугам бүр өөрийн 2–98-р перцентилийн сунгалттай ({0}). Нүд бүр өөрийн утгын өнгөтэй хавтгай блок."],
        ["On the fixed scale its quantity's shells are drawn on ({0}). Each cell is a flat block of its own value's colour; the cells beyond the run's depth of investigation are faint, at {1} of the opacity, and the black line steps along the boundary of the cells inside it.",
            "Хэмжигдэхүүнийхээ бүрхүүлүүдийг зурсан тогтмол шкалаар ({0}). Нүд бүр өөрийн утгын өнгөтэй хавтгай блок; ажиллагааны судалгааны гүнээс цаашх нүднүүд тод байдлын {1}-ээр бүдэг, хар шугам нь гүн доторх нүднүүдийн заагаар шатлан явна."],
        ["Each line on its own 2nd-98th percentile stretch ({0}). Each cell is a flat block of its own value's colour; the cells beyond the run's depth of investigation are faint, at {1} of the opacity, and the black line steps along the boundary of the cells inside it.",
            "Шугам бүр өөрийн 2–98-р перцентилийн сунгалттай ({0}). Нүд бүр өөрийн утгын өнгөтэй хавтгай блок; ажиллагааны судалгааны гүнээс цаашх нүднүүд тод байдлын {1}-ээр бүдэг, хар шугам нь гүн доторх нүднүүдийн заагаар шатлан явна."],
        ["The model cells every member of its sensitivity ensemble puts at or above {0} of {1} in inversion {2}, drawn faint at {3} of the opacity of bodies and shells, those beyond the depth of investigation its shell is judged by fainter still.",
            "Мэдрэмжийн ансамблийн бүх гишүүн {2} урвуу бодлогод {1}-ийн {0}-д буюу түүнээс дээш гаргасан загварын нүднүүд, биет ба бүрхүүлийн тод байдлын {3}-ээр бүдэг зурсан; бүрхүүлийн үнэлсэн судалгааны гүнээс цаашх нь бүр ч бүдэг."],
        ["The model cells any member of its sensitivity ensemble puts at or above {0} of {1} in inversion {2}, drawn faint at {3} of the opacity of bodies and shells, those beyond the depth of investigation its shell is judged by fainter still.",
            "Мэдрэмжийн ансамблийн аль нэг гишүүн {2} урвуу бодлогод {1}-ийн {0}-д буюу түүнээс дээш гаргасан загварын нүднүүд, биет ба бүрхүүлийн тод байдлын {3}-ээр бүдэг зурсан; бүрхүүлийн үнэлсэн судалгааны гүнээс цаашх нь бүр ч бүдэг."],
        ["These shells are not drawn, as their model is not at hand, records no depth of investigation its inversion judged, or holds no cell at their level: {0}.",
            "Эдгээр бүрхүүлийг зураагүй, учир нь загвар нь байхгүй, урвуу бодлого нь үнэлсэн судалгааны гүнээ бүртгээгүй, эсвэл тэдгээрийн түвшинд нэг ч нүдгүй: {0}."],
        // The inversions whose shells the view contoured itself (interpretation_scene._contoured_notes).
        ["The runs of these inversions kept their models but drew no shells, so the view contoured them itself with the body code and the settings each run records (its levels, depth-of-investigation threshold, sensitivity cutoff, core depth, inducing field and ground): {0}.",
            "Эдгээр урвуу бодлогын ажиллагаа загвараа хадгалсан боловч бүрхүүл зураагүй тул харагдац тэдгээрийг биетийн кодоор, ажиллагаа бүрийн бүртгэсэн тохиргоогоор (түвшин, судалгааны гүний босго, мэдрэмжийн хязгаар, цөмийн гүн, өдөөгч орон ба газар) өөрөө контурласан: {0}."],
        ["The view also contoured these levels it declares, which their runs never drew: {0}.",
            "Харагдац мөн өөрийн тодорхойлсон, ажиллагаа нь хэзээ ч зураагүй эдгээр түвшнийг контурласан: {0}."],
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
    // The Mongolian of names the pipeline holds in both languages and sends with each page (the
    // deposit models' short names, which the glossary carries: SceneGlossary), so the dictionary
    // keeps no copy of them.
    let learned: Record<string, string> = {};
    function learn(words: Record<string, string>) { learned = {...learned, ...words}; }
    function named(value: string) { return (project[language] || {})[value] || value; }
    function lookup(value: string): string | undefined {
        const own = (project[language] || {})[value];
        if (own) return own;
        if (language !== 'mn') return undefined;
        if (MN[value]) return MN[value];
        if (learned[value]) return learned[value];
        for (const {pattern, order, to} of COMPILED) {
            const match = pattern.exec(value);
            if (match) return to.replace(/\{(\d)\}/g, (_, slot: string) => named(match[order.indexOf(+slot) + 1]));
        }
        return undefined;
    }
    function t(text: string): string;
    function t(text: string | null | undefined): string | null | undefined;
    // A licence's translations may give English too (``en``), for the words its sources record
    // only in Mongolian, such as a geological map's unit names and descriptions.
    function t(text: string | null | undefined) {
        if (text == null || (language === 'en' && !project.en)) return text;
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
    return {configure, learn, t, format, letter, escapeHTML, set, during, onChange: (listener: (code: string) => void) => listeners.push(listener), get language() { return language; }};
})();
