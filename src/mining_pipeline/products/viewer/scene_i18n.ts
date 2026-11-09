// scene_i18n.js is generated from scene_i18n.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The page's words in English or Mongolian. Data names (hole ids, run ids, band names) stay as
   recorded; the page's own words and the project's names (from the scene's translations) change. */
const SceneI18n = (() => {
    const MN: Record<string, string> = {
        // Toolbar and panels
        'Go to': 'Очих', 'Plan': 'План', 'N': 'Х', 'S': 'Ө', 'E': 'З', 'W': 'Б', '3-D': '3D',
        'Plan view, north up': 'Дээрээс харах, хойд зүг дээш', 'Look north': 'Хойд зүг рүү харах',
        'Look south': 'Өмнөд зүг рүү харах', 'Look east': 'Зүүн зүг рүү харах', 'Look west': 'Баруун зүг рүү харах',
        'Oblique view': 'Ташуу харагдац', 'Reset': 'Анхны', 'Back to the opening view (R)': 'Анхны харагдац руу буцах (R)',
        'Slice': 'Огтлол', 'Measure': 'Хэмжих', 'Snapshot': 'Зураг авах', 'About': 'Мэдээлэл',
        'Save the view as a PNG image with its title, scale and north arrow': 'Харагдацыг гарчиг, масштаб, хойд зүгийн сумтай PNG зураг болгон хадгалах',
        'Hide panels': 'Самбар нуух', 'Show panels': 'Самбар харуулах', 'Close': 'Хаах', 'Back': 'Буцах',
        'Legend': 'Тэмдэглэгээ', 'About this view': 'Энэ харагдацын тухай', 'Notes': 'Тэмдэглэл', 'Controls': 'Удирдлага',
        'Left-drag: rotate | Right-drag / Shift-drag / middle-drag: pan | Wheel: zoom | R: reset view | H: panels':
            'Зүүн товч чирэх: эргүүлэх | Баруун товч / Shift / дунд товч чирэх: шилжүүлэх | Дугуй: томруулах | R: анхны харагдац | H: самбар',
        'Click a feature for its details. Esc returns to the overview.': 'Дэлгэрэнгүйг харахын тулд объект дээр дарна уу. Esc товч тоймд буцаана.',
        'Run': 'Ажиллагаа',
        // Layer tree
        'Drilling': 'Өрөмдлөг', 'Drill holes': 'Өрмийн цооног', 'recorded': 'бүртгэгдсэн', 'proposed': 'төлөвлөсөн',
        'Label historical holes': 'Түүхэн цооногийн нэрийг харуулах', 'Historical trenches': 'Түүхэн суваг',
        'Geophysics': 'Геофизик', '3-D models': '3D загвар',
        'Show shells beyond the depth of investigation (faint)': 'Судалгааны гүнээс доорх хэсгийг бүдэг харуулах',
        'within the depth of investigation': 'судалгааны гүнд', 'Table of shell parts': 'Биетийн хэсгүүдийн хүснэгт',
        'Sections': 'Огтлол', 'Geochemistry': 'Геохими', 'Maps and remote sensing': 'Зураг ба зайнаас тандан судлал',
        'Ground image': 'Газрын зураг', 'Image opacity': 'Зургийн тод байдал', 'None': 'Байхгүй',
        'Base map': 'Суурь зураг', 'Magnetic maps': 'Соронзон зураг', 'Remote sensing': 'Зайнаас тандан судлал',
        'Areas and lines': 'Талбай ба шугам', 'Areas': 'Талбайнууд', 'IP lines': 'ӨТ шугамууд',
        'Licence boundary': 'Тусгай зөвшөөрлийн хил', 'Licence-wide': 'Тусгай зөвшөөрлийн хэмжээнд', 'Display': 'Харагдац',
        'Vertical exaggeration': 'Босоо томруулалт', 'Shell opacity': 'Биетийн тод байдал',
        'Ground grid and coordinates': 'Газрын тор ба координат', 'Floor': 'Ёроол',
        'Depth-to-top droppers': 'Оройн гүний шугам', 'Geometric axes': 'Геометрийн тэнхлэг',
        'MVI directions': 'MVI чиглэл', 'More thresholds': 'Бусад босго', 'below ground': 'газраас доош', 'Geology layers': 'Геологийн давхарга', 'Label all parts': 'Бүх хэсгийн нэрийг харуулах', 'Other': 'Бусад',
        // Models
        'Magnetic susceptibility': 'Соронзон мэдрэмж', 'Magnetisation amplitude (MVI)': 'Соронзлолын далайц (MVI)',
        'Chargeability': 'Цэнэглэгдэх чадвар', 'Resistivity': 'Хувийн цахилгаан эсэргүүцэл',
        'chargeable threshold': 'цэнэглэгдэлтийн босго', 'fixed cutoff': 'тогтмол босго',
        'airborne magnetics': 'агаарын соронзон хайгуул', 'ground magnetics': 'явган соронзон хайгуул',
        'magnetics': 'соронзон хайгуул', '3-D IP': '3D ӨТ',
        'IP sections: chargeability': 'ӨТ огтлол: цэнэглэгдэх чадвар', 'IP sections: resistivity': 'ӨТ огтлол: хувийн эсэргүүцэл',
        'Terrain hillshade (sun 315/45)': 'Рельефийн сүүдэрлэлт (нар 315/45)',
        // Status, compass, tools
        'Cursor': 'Курсор', 'RL': 'Өндөр', 'VE': 'Босоо томруулалт', 'north': 'хойд', 'scale at the view centre': 'харагдацын төв дэх масштаб',
        'Off': 'Унтраах', 'Vertical section': 'Босоо огтлол', 'Horizontal cut': 'Хэвтээ огтлол', 'Azimuth': 'Азимут',
        'Position': 'Байрлал', 'Thickness': 'Зузаан', 'Elevation': 'Өндөр', 'Through the view centre': 'Харагдацын төвөөр',
        'Face the section': 'Огтлол руу харах', 'Click two points on the view.': 'Харагдац дээр хоёр цэг дарна уу.',
        'Click the second point.': 'Хоёр дахь цэгийг дарна уу.', 'Slope distance': 'Налуу зай', 'Horizontal distance': 'Хэвтээ зай',
        'Vertical difference': 'Өндрийн зөрүү', 'Plunge': 'Уналт', 'Clear': 'Цэвэрлэх', 'Nothing drawn under the cursor.': 'Курсорын доор зураг алга.',
        // Drill logs and details
        'Drillhole log channel': 'Цооногийн өгөгдлийн давхарга', 'Hole status': 'Цооногийн төлөв',
        'No value recorded / gap': 'Утга бүртгэгдээгүй / завсар', 'Actual / historical hole': 'Бодит / түүхэн цооног',
        'Planned hole': 'Төлөвлөсөн цооног', 'recorded descriptions / categories': 'бүртгэгдсэн тодорхойлолт / ангилал', 'Current drill hole': 'Одоогийн өрмийн цооног', 'Historical drill hole': 'Түүхэн өрмийн цооног',
        'Inversion body': 'Урвуу бодлогын биет', 'Mapped feature': 'Зурагласан объект',
        'Tube width is a display symbol, not the physical borehole diameter.': 'Хоолойн өргөн нь зөвхөн тэмдэг бөгөөд цооногийн бодит диаметр биш.',
        'Depth': 'Гүн', 'Easting': 'Зүүн координат', 'Northing': 'Хойд координат', 'Azimuth deg': 'Азимут, град', 'Dip deg': 'Налуу, град',
        'Type': 'Төрөл', 'Source': 'Эх сурвалж', 'Volume m3': 'Эзлэхүүн м3', 'Length m': 'Урт м', 'Width m': 'Өргөн м', 'Height m': 'Өндөр м',
        'Top m below ground': 'Орой, газраас доош м', 'Base m below ground': 'Ёроол, газраас доош м',
        'Body / part': 'Биет / хэсэг', 'Test hole': 'Шалгах цооног',
    };
    const PREFIXES: [string, string][] = [['Surface samples: ', 'Гадаргын дээж: '], ['Satellite (', 'Хиймэл дагуул ('], ['Mineral systems (', 'Ашигт малтмалын систем (']];
    const SUFFIXES: [string, string][] = [[': merged residual field', ': нэгтгэсэн үлдэгдэл соронзон орон'], [': residual field, walking survey', ': үлдэгдэл соронзон орон, явган зураглал']];
    const KEY = 'mining-pipeline.scene.language';
    let language: string = 'en', project: Record<string, Record<string, string> | undefined> = {}, listeners: ((code: string) => void)[] = [];
    function configure(scene: {translations?: Record<string, Record<string, string>>} | null | undefined) {
        project = (scene && scene.translations) || {};
        try { const saved = localStorage.getItem(KEY); if (saved === 'mn' || saved === 'en') language = saved; } catch {}
    }
    function t(text: string): string;
    function t(text: string | null | undefined): string | null | undefined;
    function t(text: string | null | undefined) {
        if (language === 'en' || text == null) return text;
        const value = String(text), own = (project[language] || {})[value];
        if (own) return own;
        if (language === 'mn') {
            if (MN[value]) return MN[value];
            for (const [from, to] of PREFIXES) if (value.startsWith(from)) return to + value.slice(from.length);
            for (const [from, to] of SUFFIXES) if (value.endsWith(from)) return value.slice(0, -from.length) + to;
        }
        return value;
    }
    function set(code: string | undefined) {
        if (code !== 'en' && code !== 'mn') return;
        language = code;
        try { localStorage.setItem(KEY, code); } catch {}
        for (const listener of listeners) listener(code);
    }
    return {configure, t, set, onChange: (listener: (code: string) => void) => listeners.push(listener), get language() { return language; }};
})();
