-- Which embedding models the stored chunk vectors were made with: names only, never content. A service compares
-- them with its own embedder when it starts, because a query embedded by a different model ranks chunks at random
-- and the answers degrade without any error.

CREATE FUNCTION app.embed_models() RETURNS SETOF text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT DISTINCT c.embed_model FROM app.chunks c
$$;

REVOKE ALL ON FUNCTION app.embed_models() FROM PUBLIC;
GRANT SELECT (embed_model) ON app.chunks TO cw_acl;
GRANT EXECUTE ON FUNCTION app.embed_models() TO cw_app, cw_acl;
