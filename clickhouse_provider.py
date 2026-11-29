import logging
import math
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import clickhouse_connect
from pygeoapi.provider.base import BaseProvider, ProviderConnectionError, ProviderQueryError

LOGGER = logging.getLogger(__name__)

try:
    from rhealpixdggs.dggs import RHEALPixDGGS
    from rhealpixdggs.ellipsoids import WGS84_ELLIPSOID

    _RHEALPIX_DGGS = RHEALPixDGGS(
        ellipsoid=WGS84_ELLIPSOID,
        north_square=0,
        south_square=0,
        N_side=3,
    )
except ImportError:  # pragma: no cover
    _RHEALPIX_DGGS = None


class ClickHouseProvider(BaseProvider):
    """OGC API - Features provider backed by ClickHouse and rHEALPix DGGS."""

    def __init__(self, provider_def: Dict[str, Any]):
        """Initialize provider configuration and ClickHouse client parameters."""
        super().__init__(provider_def)

        data_cfg = provider_def.get("data", {})
        self.host: str = data_cfg.get("host", "localhost")
        self.port: int = int(data_cfg.get("port", 8123))
        self.username: str = data_cfg.get("username", "default")
        self.password: str = data_cfg.get(
            "password", os.environ.get("CLICKHOUSE_PASSWORD", "")
        )
        self.database: str = data_cfg.get("database", "default")
        self.table: str = data_cfg["table"]

        self.id_field: str = provider_def.get(
            "id_field", data_cfg.get("id_field", "id")
        )
        self.rhealpix_field: str = provider_def.get(
            "rhealpix_field", data_cfg.get("rhealpix_field", "rhealpix")
        )
        self.geometry_mode: str = provider_def.get(
            "geometry_mode", data_cfg.get("geometry_mode", "point")
        ).lower()
        self.rhealpix_resolution: Optional[int] = provider_def.get(
            "rhealpix_resolution", data_cfg.get("rhealpix_resolution")
        )
        self.srid: int = int(data_cfg.get("srid", 4326))

        self._client = None
        self._columns: Optional[Dict[str, str]] = None

    def _get_client(self):
        """Return an active clickhouse_connect client."""
        if self._client is None:
            try:
                self._client = clickhouse_connect.get_client(
                    host=self.host,
                    port=self.port,
                    username=self.username,
                    password=self.password,
                    database=self.database,
                )
            except Exception as err:
                msg = f"Failed to connect to ClickHouse at {self.host}:{self.port}: {err}"
                LOGGER.error(msg)
                raise ProviderConnectionError(msg) from err
        return self._client

    def _get_columns(self) -> Dict[str, str]:
        """Inspect and cache column names and ClickHouse types for the configured table."""
        if self._columns is not None:
            return self._columns

        client = self._get_client()
        query = (
            "SELECT name, type FROM system.columns "
            "WHERE database = {db:String} AND table = {tbl:String} "
            "ORDER BY position"
        )
        try:
            result = client.query(
                query, parameters={"db": self.database, "tbl": self.table}
            )
        except Exception as err:
            raise ProviderQueryError(
                f"Failed to inspect columns for {self.database}.{self.table}: {err}"
            ) from err

        cols = {row[0]: row[1] for row in result.result_rows}
        if not cols:
            raise ProviderQueryError(
                f"Table {self.database}.{self.table} not found or has no columns."
            )
        self._columns = cols
        return self._columns

    @staticmethod
    def _validate_identifier(name: str) -> str:
        """Allow only safe SQL identifiers (letters, digits, underscores)."""
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_(). + -]*$", name):
            raise ProviderQueryError(f"Unsafe SQL identifier: {name!r}")
        return name

    def _qualified_table(self) -> str:
        db = self._validate_identifier(self.database)
        tbl = self._validate_identifier(self.table)
        return f"`{db}`.`{tbl}`"

    def get_fields(self) -> Dict[str, str]:
        """Return mapping of property names to OpenAPI/JSON types."""
        cols = self._get_columns()
        fields: Dict[str, str] = {}
        for col_name, ch_type in cols.items():
            if col_name == self.id_field:
                continue
            t_upper = ch_type.upper()
            if any(k in t_upper for k in ("INT", "UINT")):
                fields[col_name] = "integer"
            elif any(k in t_upper for k in ("FLOAT", "DECIMAL")):
                fields[col_name] = "number"
            elif "BOOL" in t_upper:
                fields[col_name] = "boolean"
            elif "DATE" in t_upper:
                fields[col_name] = "string"
            else:
                fields[col_name] = "string"
        return fields

    def _build_where_clause(
        self,
        columns: Dict[str, str],
        bbox: Optional[List[float]] = None,
        properties: Optional[List[Tuple[str, Any]]] = None,
        filterq: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        """Translate property filters and basic CQL2 filters into parameterized SQL."""
        clauses: List[str] = []
        params: Dict[str, Any] = {}
        param_idx = 0

        def next_param(val: Any) -> str:
            nonlocal param_idx
            key = f"p_{param_idx}"
            param_idx += 1
            params[key] = val
            return key

        # Direct query parameter property filters: ?prop=value
        if properties:
            for prop_name, prop_val in properties:
                if prop_name in columns:
                    safe_col = self._validate_identifier(prop_name)
                    p_key = next_param(prop_val)
                    clauses.append(f"`{safe_col}` = {{{p_key}:String}}")

        # Basic CQL2 JSON AST translation when provided by pygeoapi
        if isinstance(filterq, dict):
            cql_sql, cql_params = self._cql_to_sql(filterq, columns, next_param)
            if cql_sql:
                clauses.append(f"({cql_sql})")
                params.update(cql_params)

        # Optional bounding-box prefilter using rHEALPix cell centroid/bounds if applicable
        if bbox and len(bbox) == 4 and self.rhealpix_field in columns:
            minx, miny, maxx, maxy = bbox
            lat_col = next((c for c in ("lat", "latitude", "y") if c in columns), None)
            lon_col = next((c for c in ("lon", "longitude", "x") if c in columns), None)
            if lat_col and lon_col:
                p_minx = next_param(float(minx))
                p_miny = next_param(float(miny))
                p_maxx = next_param(float(maxx))
                p_maxy = next_param(float(maxy))
                clauses.append(
                    f"`{self._validate_identifier(lon_col)}` BETWEEN {{{p_minx}:Float64}} AND {{{p_maxx}:Float64}} "
                    f"AND `{self._validate_identifier(lat_col)}` BETWEEN {{{p_miny}:Float64}} AND {{{p_maxy}:Float64}}"
                )

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    def _cql_to_sql(
        self,
        node: Dict[str, Any],
        columns: Dict[str, str],
        next_param,
    ) -> Tuple[str, Dict[str, Any]]:
        """Translate simple CQL2 JSON filter nodes into SQL expressions."""
        op = node.get("op")
        args = node.get("args", [])
        local_params: Dict[str, Any] = {}

        if op in ("and", "or") and isinstance(args, list):
            parts = []
            for child in args:
                if isinstance(child, dict):
                    sql_part, p_part = self._cql_to_sql(child, columns, next_param)
                    if sql_part:
                        parts.append(f"({sql_part})")
                        local_params.update(p_part)
            joiner = " AND " if op == "and" else " OR "
            return joiner.join(parts), local_params

        if op == "not" and len(args) == 1 and isinstance(args[0], dict):
            sql_part, p_part = self._cql_to_sql(args[0], columns, next_param)
            if sql_part:
                return f"NOT ({sql_part})", p_part

        if len(args) == 2 and isinstance(args[0], dict) and "property" in args[0]:
            prop_name = args[0]["property"]
            if prop_name not in columns:
                return "", {}
            safe_col = self._validate_identifier(prop_name)
            rhs = args[1]

            sql_op_map = {
                "=": "=",
                "==": "=",
                "<>": "!=",
                "!=": "!=",
                "<": "<",
                "<=": "<=",
                ">": ">",
                ">=": ">=",
            }
            if op in sql_op_map and not isinstance(rhs, dict):
                p_key = next_param(rhs)
                if isinstance(rhs, (int, float)) and not isinstance(rhs, bool):
                    ch_type = "Float64" if isinstance(rhs, float) else "Int64"
                    return f"`{safe_col}` {sql_op_map[op]} {{{p_key}:{ch_type}}}", {
                        p_key: rhs
                    }
                return f"`{safe_col}` {sql_op_map[op]} {{{p_key}:String}}", {
                    p_key: str(rhs)
                }

            if op == "like" and isinstance(rhs, str):
                like_pattern = rhs.replace("%", ".*").replace("_", ".")
                p_key = next_param(f"^{like_pattern}$")
                return f"match(toString(`{safe_col}`), {{{p_key}:String}})", {
                    p_key: f"^{like_pattern}$"
                }

            if op == "isNull":
                return f"`{safe_col}` IS NULL", {}

            if op == "in" and isinstance(rhs, list) and rhs:
                placeholders = []
                for item in rhs:
                    p_key = next_param(str(item))
                    placeholders.append(f"{{{p_key}:String}}")
                    local_params[p_key] = str(item)
                return (
                    f"toString(`{safe_col}`) IN ({', '.join(placeholders)})",
                    local_params,
                )

        return "", {}

    def _rhealpix_to_geometry(self, cell_id: Any) -> Optional[Dict[str, Any]]:
        """Convert a rHEALPix cell identifier into a GeoJSON Point or Polygon."""
        if not cell_id or _RHEALPIX_DGGS is None:
            return None

        cell_str = str(cell_id).strip()
        if not cell_str:
            return None

        try:
            # rHEALPix cell names start with a single resolution/zone char followed by digits 0..8
            res = self.rhealpix_resolution
            if res is None:
                res = max(0, len(cell_str) - 1)
            cell = _RHEALPIX_DGGS.cell((cell_str[0],) + tuple(int(ch) for ch in cell_str[1:]))

            if self.geometry_mode == "polygon":
                # vertices(plane=False) yields (lon, lat) pairs in degrees
                coords = [[float(lon), float(lat)] for lon, lat in cell.vertices(plane=False)]
                if coords and coords[0] != coords[-1]:
                    coords.append(coords[0])
                return {"type": "Polygon", "coordinates": [coords]}

            lon, lat = cell.centroid(plane=False)
            if math.isnan(lon) or math.isnan(lat):
                return None
            return {"type": "Point", "coordinates": [float(lon), float(lat)]}
        except Exception as err:
            LOGGER.debug("Could not convert rHEALPix cell %r to geometry: %s", cell_id, err)
            return None

    @staticmethod
    def _serialize_value(val: Any) -> Any:
        """Convert ClickHouse/Python values into JSON-serializable primitives."""
        if val is None:
            return None
        if isinstance(val, (datetime,)):
            return val.isoformat()
        if hasattr(val, "isoformat"):
            return val.isoformat()
        if isinstance(val, (bytes, bytearray)):
            return val.decode("utf-8", errors="replace")
        return val

    def query(
        self,
        offset: int = 0,
        limit: int = 10,
        resulttype: str = "results",
        bbox: Optional[List[float]] = None,
        datetime_: Optional[str] = None,
        properties: Optional[List[Tuple[str, Any]]] = None,
        sortby: Optional[List[Dict[str, str]]] = None,
        select_properties: Optional[List[str]] = None,
        skip_geometry: bool = False,
        q: Optional[str] = None,
        filterq: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Query ClickHouse and return a pygeoapi-compatible GeoJSON FeatureCollection."""
        client = self._get_client()
        columns = self._get_columns()
        qualified_tbl = self._qualified_table()

        safe_offset = max(0, int(offset or 0))
        safe_limit = max(0, int(limit if limit is not None else 10))

        where_sql, params = self._build_where_clause(
            columns=columns,
            bbox=bbox,
            properties=properties,
            filterq=filterq,
        )

        # Always compute an integer count so numberMatched is never None
        count_sql = f"SELECT count() FROM {qualified_tbl} {where_sql}"
        try:
            count_res = client.query(count_sql, parameters=params)
            matched_count = int(count_res.result_rows[0][0]) if count_res.result_rows else 0
        except Exception as err:
            raise ProviderQueryError(f"ClickHouse count query failed: {err}") from err

        if resulttype == "hits":
            return {
                "type": "FeatureCollection",
                "features": [],
                "numberMatched": matched_count,
                "numberReturned": 0,
                "timeStamp": datetime.now(timezone.utc).isoformat(),
                "links": [],
            }

        selected_cols = list(columns.keys())
        if select_properties:
            requested = [c for c in select_properties if c in columns]
            if self.id_field in columns and self.id_field not in requested:
                requested.insert(0, self.id_field)
            if self.rhealpix_field in columns and self.rhealpix_field not in requested:
                requested.append(self.rhealpix_field)
            if requested:
                selected_cols = requested

        select_sql = ", ".join(f"`{self._validate_identifier(c)}`" for c in selected_cols)

        order_sql = ""
        if sortby:
            order_parts = []
            for item in sortby:
                prop = item.get("property")
                direction = "DESC" if str(item.get("direction", "ASC")).upper() == "DESC" else "ASC"
                if prop in columns:
                    order_parts.append(f"`{self._validate_identifier(prop)}` {direction}")
            if order_parts:
                order_sql = f"ORDER BY {', '.join(order_parts)}"

        data_sql = (
            f"SELECT {select_sql} FROM {qualified_tbl} {where_sql} "
            f"{order_sql} LIMIT {{lim:UInt64}} OFFSET {{off:UInt64}}"
        )
        data_params = dict(params)
        data_params["lim"] = safe_limit
        data_params["off"] = safe_offset

        try:
            rows_res = client.query(data_sql, parameters=data_params)
        except Exception as err:
            raise ProviderQueryError(f"ClickHouse data query failed: {err}") from err

        features: List[Dict[str, Any]] = []
        for row in rows_res.result_rows:
            row_dict = dict(zip(selected_cols, row))
            raw_id = row_dict.get(self.id_field)
            feature_id = self._serialize_value(raw_id) if raw_id is not None else len(features) + safe_offset

            geometry = None
            if not skip_geometry and self.rhealpix_field in row_dict:
                geometry = self._rhealpix_to_geometry(row_dict.get(self.rhealpix_field))

            props: Dict[str, Any] = {}
            for k, v in row_dict.items():
                if k == self.id_field:
                    continue
                props[k] = self._serialize_value(v)

            features.append(
                {
                    "type": "Feature",
                    "id": feature_id,
                    "geometry": geometry,
                    "properties": props,
                }
            )

        return {
            "type": "FeatureCollection",
            "features": features,
            "numberMatched": int(matched_count),
            "numberReturned": int(len(features)),
            "timeStamp": datetime.now(timezone.utc).isoformat(),
            "links": [],
        }

    def get(self, identifier: str, **kwargs) -> Dict[str, Any]:
        """Retrieve a single feature by its configured id_field."""
        client = self._get_client()
        columns = self._get_columns()
        qualified_tbl = self._qualified_table()
        safe_id_col = self._validate_identifier(self.id_field)
        select_sql = ", ".join(f"`{self._validate_identifier(c)}`" for c in columns.keys())

        sql = (
            f"SELECT {select_sql} FROM {qualified_tbl} "
            f"WHERE toString(`{safe_id_col}`) = {{fid:String}} LIMIT 1"
        )
        try:
            res = client.query(sql, parameters={"fid": str(identifier)})
        except Exception as err:
            raise ProviderQueryError(f"ClickHouse get({identifier!r}) failed: {err}") from err

        if not res.result_rows:
            raise ProviderQueryError(f"Feature {identifier!r} not found.")

        row_dict = dict(zip(columns.keys(), res.result_rows[0]))
        geometry = self._rhealpix_to_geometry(row_dict.get(self.rhealpix_field))
        props = {
            k: self._serialize_value(v)
            for k, v in row_dict.items()
            if k != self.id_field
        }

        return {
            "type": "Feature",
            "id": self._serialize_value(row_dict.get(self.id_field, identifier)),
            "geometry": geometry,
            "properties": props,
        }
