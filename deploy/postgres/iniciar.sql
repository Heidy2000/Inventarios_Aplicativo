-- Se ejecuta solo la primera vez que se crea el volumen del contenedor.
--   inventarios_local: la que usa la app en local (streamlit run app.py).
--   inventarios_test:  la que usan las pruebas; se BORRA en cada corrida.
CREATE DATABASE inventarios_test OWNER inventarios;
