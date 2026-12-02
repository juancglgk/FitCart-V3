import json, os, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import llm


class FakeErr(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class Prov:
    """Proveedor falso: lista de resultados (str = respuesta, Exception = fallo)."""
    def __init__(self, nombre, guion):
        self.nombre, self.guion, self.llamadas = nombre, list(guion), 0
        self.modelo = "m"
    def generar(self, prompt):
        self.llamadas += 1
        x = self.guion.pop(0)
        if isinstance(x, Exception):
            raise x
        return x, f"{self.nombre}:m"


class TestEspera(unittest.TestCase):
    def test_parseo(self):
        self.assertEqual(llm.segundos_de_espera("... 'retryDelay': '49s'"), 49.0)
        self.assertEqual(llm.segundos_de_espera("Please retry in 12.5s."), 12.5)
        self.assertEqual(llm.segundos_de_espera("Please try again in 1m5.2s"), 65.2)
        self.assertEqual(llm.segundos_de_espera("try again in 300ms"), 0.3)
        self.assertEqual(llm.segundos_de_espera("nada", 7), 7)

    def test_cuota_diaria(self):
        self.assertTrue(llm.es_cuota_diaria("GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
        self.assertTrue(llm.es_cuota_diaria("Rate limit reached ... tokens per day (TPD)"))
        self.assertFalse(llm.es_cuota_diaria("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"))


class TestReintentos(unittest.TestCase):
    def setUp(self):
        self._sleep = time.sleep
        self.esperas = []
        time.sleep = lambda s: self.esperas.append(s)
    def tearDown(self):
        time.sleep = self._sleep

    def test_429_por_minuto_espera_y_reintenta(self):
        n = {"i": 0}
        def f():
            n["i"] += 1
            if n["i"] < 3:
                raise FakeErr(429, "RESOURCE_EXHAUSTED PerMinute retryDelay: '20s'")
            return "ok"
        self.assertEqual(llm._reintentar(f, "t", log=lambda *_: None), "ok")
        self.assertEqual(self.esperas, [21.0, 21.0])

    def test_429_diaria_no_reintenta(self):
        def f(): raise FakeErr(429, "PerDay quota exceeded")
        with self.assertRaises(llm.CuotaAgotada):
            llm._reintentar(f, "t", log=lambda *_: None)
        self.assertEqual(self.esperas, [])

    def test_clave_invalida_falla_rapido(self):
        def f(): raise FakeErr(403, "API key not valid")
        with self.assertRaises(llm.LLMError):
            llm._reintentar(f, "t", log=lambda *_: None)

    def test_503_backoff(self):
        n = {"i": 0}
        def f():
            n["i"] += 1
            if n["i"] == 1: raise FakeErr(503, "model overloaded")
            return "ok"
        self.assertEqual(llm._reintentar(f, "t", log=lambda *_: None), "ok")
        self.assertEqual(self.esperas, [4])


class TestCadena(unittest.TestCase):
    def test_fallback_cuando_el_primero_se_agota(self):
        g = Prov("gemini", [llm.CuotaAgotada("gemini sin cuota")])
        q = Prov("groq", ["A", "B"])
        c = llm.Cadena([g, q], log=lambda *_: None)
        self.assertEqual(c.generar("p"), ("A", "groq:m"))
        self.assertEqual(c.generar("p"), ("B", "groq:m"))
        self.assertEqual(g.llamadas, 1)  # no se vuelve a intentar un proveedor agotado

    def test_sin_proveedores(self):
        c = llm.Cadena([Prov("a", [llm.CuotaAgotada("x")])], log=lambda *_: None)
        with self.assertRaises(llm.SinProveedores):
            c.generar("p")


class TestCache(unittest.TestCase):
    def test_ciclo_y_caducidad(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = os.path.join(d, "c.json")
            c = llm.CacheLLM(ruta)
            k = llm.CacheLLM.clave("prompt")
            self.assertIsNone(c.obtener(k))
            c.guardar_entrada(k, '{"ofertas":[]}', "gemini:x")
            c.guardar_entrada("vacia", "", "x")          # no se cachean respuestas vacías
            c.datos["vieja"] = {"res": "x", "modelo": "m", "visto": "2020-01-01"}
            c.volcar()
            c2 = llm.CacheLLM(ruta)
            self.assertEqual(c2.obtener(k)[0], '{"ofertas":[]}')
            self.assertNotIn("vieja", c2.datos)
            self.assertNotIn("vacia", c2.datos)

    def test_desactivada(self):
        c = llm.CacheLLM("no_importa.json", activa=False)
        c.guardar_entrada("k", "x", "m")
        self.assertIsNone(c.obtener("k"))


class TestEntorno(unittest.TestCase):
    def test_sin_claves_cadena_vacia(self):
        viejo = {k: os.environ.pop(k, None) for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_COMPAT_API_KEY")}
        try:
            c = llm.crear_cadena_desde_entorno(lambda *_: None)
            self.assertFalse(c.activa)
        finally:
            for k, v in viejo.items():
                if v is not None: os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
