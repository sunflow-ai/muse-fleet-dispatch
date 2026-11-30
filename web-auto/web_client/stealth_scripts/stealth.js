(() => {
    const _sym = Symbol.for("__core_runtime_state__");
    if (Function.prototype.toString && Function.prototype.toString[_sym]) return;
    try {
        Object.defineProperty(Function.prototype.toString, _sym, { value: true, configurable: true });
    } catch (e) {}

    // 1. makeNative 与 Function.prototype.toString 伪装引擎
    const nativeFns = new WeakMap();
    const originalToString = Function.prototype.toString;

    const customToString = function toString() {
        if (typeof this === 'function' && nativeFns.has(this)) {
            return nativeFns.get(this);
        }
        return originalToString.call(this);
    };

    nativeFns.set(customToString, 'function toString() { [native code] }');
    try {
        Object.defineProperty(customToString, 'name', { value: 'toString', configurable: true });
        Object.defineProperty(customToString, 'length', { value: 0, configurable: true });
        Function.prototype.toString = customToString;
    } catch (e) {}

    const makeNative = (fn, name = '') => {
        try {
            Object.defineProperty(fn, 'name', { value: name, configurable: true });
            Object.defineProperty(fn, 'length', { value: 0, configurable: true });
            nativeFns.set(fn, `function ${name}() { [native code] }`);
            fn.toString = customToString;
        } catch (e) {}
        return fn;
    };

    // 2. 原型链原生 Getter 伪装
    const spoofGetter = (proto, prop, val, getterName) => {
        try {
            const name = getterName || `get ${prop}`;
            const getter = makeNative(function() { return val; }, name);
            Object.defineProperty(proto, prop, { get: getter, configurable: true, enumerable: true });
        } catch (e) {}
    };

    spoofGetter(Navigator.prototype, 'platform', 'Win32');
    spoofGetter(Navigator.prototype, 'deviceMemory', 8);
    spoofGetter(Navigator.prototype, 'hardwareConcurrency', 8);
    spoofGetter(Screen.prototype, 'availHeight', 1040);
    spoofGetter(Screen.prototype, 'availTop', 0);
    spoofGetter(Screen.prototype, 'availLeft', 0);

    // 3. 修复 Notification 默认权限状态，杜绝无头默认 denied 破绽
    try {
        if (window.Notification && Notification.permission === 'denied') {
            const notifGetter = makeNative(function() { return 'default'; }, 'get permission');
            Object.defineProperty(Notification, 'permission', { get: notifGetter, configurable: true });
        }
    } catch (e) {}

    // 4. 窗口几何补偿 (outerHeight - innerHeight)
    try {
        const getOuterH = makeNative(function() { return (window.innerHeight || 1080) + 88; }, 'get outerHeight');
        const getOuterW = makeNative(function() { return (window.innerWidth || 1920) + 16; }, 'get outerWidth');
        Object.defineProperty(window, 'outerHeight', { get: getOuterH, configurable: true });
        Object.defineProperty(window, 'outerWidth', { get: getOuterW, configurable: true });
    } catch (e) {}

    // 5. Permissions API
    try {
        if (window.navigator && navigator.permissions && navigator.permissions.query) {
            const origQuery = navigator.permissions.query;
            const fakeQuery = makeNative(function query(parameters) {
                if (parameters && parameters.name === 'notifications') {
                    return Promise.resolve({
                        state: 'default',
                        name: 'notifications',
                        onchange: null
                    });
                }
                return origQuery.apply(this, arguments);
            }, 'query');
            navigator.permissions.query = fakeQuery;
        }
    } catch (e) {}

    // 6. WebGL ANGLE 真实显卡模拟
    const hookGl = (proto) => {
        if (!proto || !proto.getParameter) return;
        const orig = proto.getParameter;
        const fakeGetParameter = makeNative(function getParameter(param) {
            if (param === 37445) return 'Google Inc. (NVIDIA)';
            if (param === 37446) return 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)';
            return orig.call(this, param);
        }, 'getParameter');
        proto.getParameter = fakeGetParameter;
    };
    try {
        if (window.WebGLRenderingContext) hookGl(WebGLRenderingContext.prototype);
        if (window.WebGL2RenderingContext) hookGl(WebGL2RenderingContext.prototype);
    } catch (e) {}

    // 7. Web Worker 穿透拦截
    try {
        const OriginalWorker = window.Worker;
        const origCreateObjectURL = URL.createObjectURL;
        const workerStealthCode = "try { if (typeof WorkerNavigator !== 'undefined') { Object.defineProperty(WorkerNavigator.prototype, 'platform', { get: () => 'Win32' }); Object.defineProperty(WorkerNavigator.prototype, 'deviceMemory', { get: () => 8 }); Object.defineProperty(WorkerNavigator.prototype, 'hardwareConcurrency', { get: () => 8 }); } } catch (e) {}";

        window.Worker = makeNative(function Worker(scriptURL, options) {
            let finalURL = scriptURL;
            if (typeof scriptURL === 'string' && (scriptURL.startsWith('blob:') || scriptURL.startsWith('data:'))) {
                try {
                    const xhr = new XMLHttpRequest();
                    xhr.open('GET', scriptURL, false);
                    xhr.send();
                    if ((xhr.status === 200 || xhr.status === 0) && xhr.responseText) {
                        const merged = workerStealthCode + "\n" + xhr.responseText;
                        finalURL = origCreateObjectURL.call(URL, new Blob([merged], { type: 'application/javascript' }));
                    }
                } catch (err) {}
            }
            return new OriginalWorker(finalURL, options);
        }, 'Worker');
    } catch (e) {}
})();
