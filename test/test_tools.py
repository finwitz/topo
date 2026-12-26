"""Tests for the mapping tools (checkout, drift, routes, brief, contracts, the slice validator) on throwaway git repositories.
usage (from topo/): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock

PIPE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline")


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True, encoding="utf-8").stdout


def tool(name, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(PIPE, name), *args], capture_output=True, text=True, encoding="utf-8")


class Repo:
    def __init__(self, root):
        self.root = root
        os.makedirs(root)
        sh(root, "git", "init", "-q")
        sh(root, "git", "config", "user.email", "t@example.invalid")
        sh(root, "git", "config", "user.name", "t")

    def write(self, path, text):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        Path(full).write_text(text, encoding="utf-8")

    def commit(self, msg="c"):
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-q", "-m", msg)
        return sh(self.root, "git", "rev-parse", "HEAD").strip()


class Tools(unittest.TestCase):
    def test_mapping_help_percentages(self):
        for name, expected in (("finish.py", "98% or more"), ("depthcheck.py", "80% or more")):
            with self.subTest(tool=name):
                result = tool(name, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertNotIn("%%", result.stdout)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = self.tmp.name
        self.repo = Repo(os.path.join(self.t, "app"))
        self.repo.write("src/a.py", "".join(f"line {i}\n" for i in range(1, 21)))
        self.repo.write("src/b.py", "x = 1\n")
        self.base = self.repo.commit()
        self.map = os.path.join(self.t, "map")
        os.makedirs(os.path.join(self.map, "parts"))
        Path(self.map, "topo.config.json").write_text(json.dumps(
            {"repos": [{"key": "app:x", "name": "X", "commit": self.base, "prefix": "app/"}]}), encoding="utf-8")
        Path(self.map, "clones.json").write_text(json.dumps({"app:x": self.repo.root}), encoding="utf-8")
        Path(self.map, "parts", "core.json").write_text(json.dumps({"area": "core", "nodes": [
            {"id": "f:app/src/a.py#early", "paths": ["app/src/a.py:2-4"]},
            {"id": "f:app/src/a.py#late", "paths": ["app/src/a.py:15-18"]},
            {"id": "f:app/src/b.py", "paths": ["app/src/b.py"]}], "edges": []}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_checkout_is_the_mapped_commit_without_uncommitted_work(self):
        self.repo.write("src/b.py", "x = 2  # uncommitted\n")
        out = os.path.join(self.t, "checkout")
        r = tool("checkout.py", self.map, "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(out, "app", "src", "b.py").read_text(encoding="utf-8"), "x = 1\n")

    def test_checkout_leaves_out_links(self):
        secret = Path(self.t, "secret.txt")
        secret.write_text("not part of the repository\n", encoding="utf-8")
        try:
            os.symlink(secret, os.path.join(self.repo.root, "src", "c.py"))
        except (OSError, NotImplementedError):
            self.skipTest("this machine cannot make symbolic links")
        self.repo.commit("link")
        out = os.path.join(self.t, "checkout")
        r = tool("checkout.py", self.map, "--out", out, "--at", "head")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(out, "app", "src", "a.py")))
        self.assertFalse(os.path.lexists(os.path.join(out, "app", "src", "c.py")))

    def test_drift_tells_cited_lines_from_the_rest(self):
        text = Path(self.repo.root, "src/a.py").read_text(encoding="utf-8").replace("line 3\n", "line three\n")
        self.repo.write("src/a.py", text)
        sh(self.repo.root, "git", "rm", "-q", "src/b.py")
        self.repo.write("src/new/c.py", "y = 1\n")
        self.repo.commit("change")
        out = os.path.join(self.t, "drift.json")
        r = tool("drift.py", self.map, "--out", out, "--fail-on-drift")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        rep = json.loads(Path(out).read_text(encoding="utf-8"))["repos"][0]
        reasons = {i["id"]: i["reason"] for i in rep["areas"]["core"]}
        self.assertEqual(reasons, {"f:app/src/a.py#early": "cited lines changed",
                                   "f:app/src/a.py#late": "file changed", "f:app/src/b.py": "gone"})
        self.assertEqual(rep["uncovered"], {"src/new": 1})

    def test_drift_names_the_features_a_change_touches(self):
        # a feature owns the boxes it cites and everything inside them
        Path(self.map, "skeleton.json").write_text(json.dumps({"nodes": [
            {"id": "x.alpha", "name": "Alpha", "kind": "group"}, {"id": "x.beta", "name": "Beta", "kind": "group"}]}), encoding="utf-8")
        Path(self.map, "parts", "core.json").write_text(json.dumps({"area": "core", "nodes": [
            {"id": "f:app/src/a.py#early", "parent": "x.alpha", "paths": ["app/src/a.py:2-4"]},
            {"id": "f:app/src/a.py#late", "parent": "x.alpha", "paths": ["app/src/a.py:15-18"]},
            {"id": "f:app/src/b.py", "parent": "x.beta", "paths": ["app/src/b.py"]}], "edges": []}), encoding="utf-8")
        Path(self.map, "features.json").write_text(json.dumps({"features": [
            {"id": "feat.a", "name": "A", "summary": "A."},
            {"id": "feat.a.one", "parent": "feat.a", "name": "One", "summary": "One.", "boxes": ["x.alpha"]},
            {"id": "feat.a.two", "parent": "feat.a", "name": "Two", "summary": "Two.", "entry": ["f:app/src/b.py"]},
            {"id": "feat.a.three", "parent": "feat.a", "name": "Three", "summary": "Three.", "boxes": ["f:app/src/a.py#late"]},
            {"id": "feat.a.four", "parent": "feat.a", "name": "Four", "summary": "Untouched.", "boxes": ["x.beta.nothing"]}]}),
            encoding="utf-8")
        text = Path(self.repo.root, "src/a.py").read_text(encoding="utf-8").replace("line 3\n", "line three\n")
        self.repo.write("src/a.py", text)
        sh(self.repo.root, "git", "rm", "-q", "src/b.py")
        self.repo.commit("change")
        out = os.path.join(self.t, "drift.json")
        r = tool("drift.py", self.map, "--out", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        feats = json.loads(Path(out).read_text(encoding="utf-8"))["repos"][0]["features"]
        self.assertEqual(list(feats), ["feat.a.one", "feat.a.three", "feat.a.two"])   # most boxes first, then by id
        self.assertEqual((feats["feat.a.one"]["boxes"], feats["feat.a.one"]["reasons"]),
                         (2, {"cited lines changed": 1, "file changed": 1}))
        self.assertEqual(feats["feat.a.two"]["reasons"], {"gone": 1})
        self.assertIn("features touched: 3 (One 2, Three 1, Two 1)", r.stdout)

    def test_no_drift(self):
        r = tool("drift.py", self.map, "--fail-on-drift")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no drift", r.stdout)

    def test_routes_spring(self):
        self.repo.write("src/Shop.java", '''@RequestMapping("/api/")
class Shop {
    @GetMapping(path = "/users/{id}", produces = "application/json")
    @Deprecated
    public User find(@PathVariable int id) { return null; }
    @RequestMapping(
        value = {"new", "/copy"}, method = {RequestMethod.POST, RequestMethod.PUT})
    void save() {}
    // @DeleteMapping("/wrong")
    String example = "@GetMapping";
    @GetMapping(BASE + "/dynamic")
    void dynamic() {}
}
class Health {
    @RequestMapping("/health")
    void check() {}
}
''')
        self.repo.write("src/Orders.kt", '''@RequestMapping(path = ["/orders", "/items"])
class Orders {
    @PostMapping
    fun add() = Unit
    @PatchMapping("/{id}")
    fun change() = Unit
    /* @GetMapping("/ignored") */
    @DeleteMapping(value = "/{id}")
    fun remove() = Unit
}
''')
        self.repo.write("src/test/Skip.java", 'class Skip { @GetMapping("/test") void test() {} }')
        self.repo.commit()
        out = os.path.join(self.t, "spring.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        expected = [["GET", "/api/users/{id}", "src/Shop.java:5"], ["ANY", "/health", "src/Shop.java:16"]]
        expected += [[verb, "/api/" + path, "src/Shop.java:8"]
                     for verb in ("POST", "PUT") for path in ("new", "copy")]
        for prefix in ("/orders", "/items"):
            expected.extend([["POST", prefix, "src/Orders.kt:4"], ["PATCH", prefix + "/{id}", "src/Orders.kt:6"],
                             ["DELETE", prefix + "/{id}", "src/Orders.kt:9"]])
        self.assertCountEqual(rows, expected)

    def test_routes_aspnet_controllers(self):
        self.repo.write("src/UsersController.cs", '''[ApiController]
[Route("api/[controller]")]
public class UsersController : ControllerBase
{
    [HttpGet]
    public IActionResult List() => Ok();

    [HttpGet("{id:int}")]
    public IActionResult Get(int id) => Ok();

    [HttpGet("~/health")]
    public IActionResult Health() => Ok();

    [HttpPost, Authorize]
    public IActionResult Create([FromBody] User user) => Ok();

    [HttpPut("/override/{id?}")]
    [HttpDelete("/override/{id}")]
    public IActionResult Edit(int id) => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api/users", "src/UsersController.cs:6"],
            ["POST", "/api/users", "src/UsersController.cs:15"],
            ["GET", "/api/users/{id}", "src/UsersController.cs:9"],
            ["GET", "/health", "src/UsersController.cs:12"],
            ["DELETE", "/override/{id}", "src/UsersController.cs:19"],
            ["PUT", "/override/{id}", "src/UsersController.cs:19"],
        ])

    def test_routes_aspnet_action_tokens_catch_alls_and_skips(self):
        self.repo.write("src/OrdersController.cs", '''[Route("[controller]/[action]")]
public class OrdersController : Controller
{
    [HttpPatch]
    public IActionResult Change() => Ok();

    [HttpGet("/absolute")]
    public IActionResult Absolute() => Ok();

    [HttpPost(BASE + "/computed")]
    public IActionResult Computed() => Ok();

    // [HttpGet("/commented")]
    /* [HttpPost("/blocked")] */
    private const string Example = "[HttpDelete(\\"/quoted\\")]";

    [HttpPost("files/{*rest}")]
    [HttpGet("older/{**rest}/{name?}")]
    [Authorize(Roles = "admin,user")]
    public IActionResult Files() => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_tokens.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/absolute", "src/OrdersController.cs:8"],
            ["PATCH", "/orders/change", "src/OrdersController.cs:5"],
            ["POST", "/orders/files/files/{rest:path}", "src/OrdersController.cs:20"],
            ["GET", "/orders/files/older/{rest:path}/{name}", "src/OrdersController.cs:20"],
        ])

    def test_routes_aspnet_named_arguments_keep_routes(self):
        self.repo.write("src/WeatherController.cs", '''[ApiController]
[Route("[controller]")]
public class WeatherController : ControllerBase
{
    [HttpGet(Name = "GetWeatherForecast")]
    public IActionResult List() => Ok();

    [HttpGet("{id}", Name = "GetUser", Order = 1)]
    public IActionResult Get(int id) => Ok();

    [HttpPost(BASE + "/computed", Name = "Add")]
    public IActionResult Add() => Ok();

    [HttpDelete(Order = 2)]
    public IActionResult Remove() => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_named.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["DELETE", "/weather", "src/WeatherController.cs:15"],
            ["GET", "/weather", "src/WeatherController.cs:6"],
            ["GET", "/weather/{id}", "src/WeatherController.cs:9"],
        ])

    def test_routes_aspnet_skips_actions_without_route_path(self):
        self.repo.write("src/HomeController.cs", '''public class HomeController : Controller
{
    [HttpPost]
    public IActionResult Edit() => Ok();

    [HttpGet("")]
    public IActionResult Root() => Ok();

    [HttpGet("about")]
    public IActionResult About() => Ok();
}

[Route("")]
public class EmptyRouteController : Controller
{
    [HttpPost]
    public IActionResult Save() => Ok();

    [HttpGet("ping")]
    public IActionResult Ping() => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_unrouted.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/", "src/HomeController.cs:7"],
            ["POST", "/", "src/HomeController.cs:17"],
            ["GET", "/about", "src/HomeController.cs:10"],
            ["GET", "/ping", "src/HomeController.cs:20"],
        ])

    def test_routes_aspnet_computed_method_route_skips_action(self):
        self.repo.write("src/UsersController.cs", '''[Route("api/[controller]")]
public class UsersController : Controller
{
    [HttpGet]
    [Route(ApiRoutes.Users.GetAll)]
    public IActionResult GetAll() => Ok();

    [HttpGet]
    [Route("all")]
    public IActionResult List() => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_computed_method_route.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api/users/all", "src/UsersController.cs:10"],
        ])

    def test_routes_aspnet_tuple_return_cites_action_line(self):
        self.repo.write("src/ItemsController.cs", '''[Route("api/[controller]")]
public class ItemsController : Controller
{
    [HttpGet]
    public Task<(int, int)> Get() => Task.FromResult((1, 2));

    [HttpGet("one")]
    public Task<(int, int)> One() => Task.FromResult((1, 2));
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_tuple.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api/items", "src/ItemsController.cs:5"],
            ["GET", "/api/items/one", "src/ItemsController.cs:8"],
        ])

    def test_routes_aspnet_method_route_supplies_missing_http_path(self):
        self.repo.write("src/UsersController.cs", '''[Route("api/users")]
public class UsersController : Controller
{
    [HttpGet]
    [Route("list")]
    public IActionResult List() => Ok();

    [Route("bulk/{id?}")]
    [HttpPost]
    public IActionResult Bulk(int id) => Ok();

    [HttpGet("single")]
    [Route("ignored")]
    public IActionResult Single() => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_method_route.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["POST", "/api/users/bulk/{id}", "src/UsersController.cs:10"],
            ["GET", "/api/users/list", "src/UsersController.cs:6"],
            ["GET", "/api/users/single", "src/UsersController.cs:14"],
        ])

    def aspnet(self, folder=".", **files):
        """The routes read from C# files given as name=text, where __ in a name stands for /."""
        for name, text in files.items():
            self.repo.write(name.replace("__", "/") + ".cs", text)
        if files:
            self.repo.commit()
        out = os.path.join(self.t, "aspnet.json")
        r = tool("routes.py", self.repo.root, folder, "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [" ".join(row) for row in json.loads(Path(out).read_text(encoding="utf-8"))]

    def test_routes_aspnet_route_inherited_from_a_base_controller(self):
        base = '''namespace Shop.Web;
[ApiController]
[Route("api/[controller]")]
public abstract class BaseApiController : ControllerBase
{
    [HttpGet("version")]
    public IActionResult Version() => Ok();

    [HttpGet("status")]
    public virtual IActionResult Status() => Ok();
}
'''
        middle = "namespace Shop.Web;\npublic abstract class SignedInBase(ILogger log) : BaseApiController;\n"
        users = '''namespace Shop.Web.Users;
public class UsersController : SignedInBase
{
    [HttpGet]
    public IActionResult List() => Ok();

    [HttpGet("state")]
    public override IActionResult Status() => Ok();
}

[Route("ops")]
public class HealthController : BaseApiController
{
    [HttpPost("ping")]
    public IActionResult Ping() => Ok();
}
'''
        expected = [
            "GET /api/users app/Users.cs:5",
            "GET /api/users/state app/Users.cs:8",
            "GET /api/users/version shared/Base.cs:7",
            "POST /ops/ping app/Users.cs:15",
            "GET /ops/status shared/Base.cs:10",
            "GET /ops/version shared/Base.cs:7",
        ]
        self.assertEqual(self.aspnet(shared__Base=base, shared__SignedIn=middle, app__Users=users), expected)
        # the base classes are found outside the folder that is read, and list nothing themselves
        self.assertEqual(self.aspnet("app"), expected)
        self.assertEqual(self.aspnet("shared"), [])

    def test_routes_aspnet_base_class_is_the_one_in_scope(self):
        def base(route, space):
            return f'namespace {space};\n[Route("{route}/[controller]")]\npublic abstract class Base : Controller {{ }}\n'
        user = 'namespace {};\npublic class {}Controller : Base {{ [HttpGet("x")] public int Get() => 1; }}\n'
        self.assertEqual(self.aspnet(
            a__Base=base("a", "One"), b__Base=base("b", "Two"), c__Base=base("c", "Three"),
            a__A=user.format("Two.Web", "Named"),      # an enclosing namespace comes before a closer folder
            b__B=user.format("Other", "Near"),         # else the closest folder
            d__D=user.format("Other", "Unsure")), [    # and none when two are as close
            "GET /b/named/x a/A.cs:2",
            "GET /b/near/x b/B.cs:2",
        ])

    def test_routes_aspnet_generic_base_and_its_plain_namesake(self):
        self.assertEqual(self.aspnet(Crud='''[Route("api/[controller]")]
public class Crud : Controller { }
public class Crud<TItem, TKey> : Crud where TItem : class
{
    [HttpDelete("{id:int}")]
    public Task<(bool, string)> Remove(TKey id) => null;
}
public class OrdersController : global::Shop.Crud<Dictionary<string, (int, int)>, int> { }
'''), ["DELETE /api/orders/{id} Crud.cs:6"])

    def test_routes_aspnet_partial_class_is_read_as_one(self):
        self.assertEqual(self.aspnet(
            Stores='[Route("stores")]\npublic partial class StoresController : Controller { }\n',
            Stores_Users='public partial class StoresController\n{\n[HttpGet("users")]\npublic int U() => 1;\n}\n',
            Stores_Other='namespace Other { public partial class StoresController { [HttpGet("o")] int O() => 1; } }\n',
        ), ["GET /o Stores_Other.cs:1", "GET /stores/users Stores_Users.cs:4"])

    def test_routes_aspnet_paths_from_constants(self):
        paths = '''namespace Shop.Contracts;
public static class ApiRoutes
{
    private const string Root = "api", Version = "v1";
    public const string Base = Root + "/" + Version;
    public static class Users
    {
        public const string All = Base + "/users";
        public const string One = $"{All}/{{id:guid}}";
        public const string Loop = Again, Again = Loop;
        public static readonly string Late = "late";
    }
}
'''
        users = '''using Shop.Contracts;
namespace Shop.Web;
public class UsersController : Controller
{
    private const string Mine = @"/mine";
    [HttpGet(ApiRoutes.Users.All)]
    public IActionResult All() => Ok();
    [HttpGet(global::Shop.Contracts.ApiRoutes.Users.One, Name = nameof(One))]
    public IActionResult One(Guid id) => Ok();
    [HttpPost(Mine + "/{" + nameof(id) + "}")]
    public IActionResult Add(int id) => Ok();
    [HttpPut(ApiRoutes.Users.Loop)]
    public IActionResult Loop() => Ok();
    [HttpPut(ApiRoutes.Users.Late)]
    public IActionResult Late() => Ok();
    [HttpPut(ApiRoutes.Users.Missing)]
    public IActionResult Missing() => Ok();
    [HttpPut(Text.Lower("x"))]
    public IActionResult Called() => Ok();
}
'''
        expected = [
            "GET /api/v1/users app/Users.cs:7",
            "GET /api/v1/users/{id} app/Users.cs:9",
            "PUT /late app/Users.cs:15",
            "POST /mine/{id} app/Users.cs:11",
        ]
        self.assertEqual(self.aspnet(shared__Paths=paths, app__Users=users), expected)
        self.assertEqual(self.aspnet("app"), expected)

    def test_routes_aspnet_constant_is_the_one_in_scope(self):
        def paths(space, value):
            return f'namespace {space};\npublic static class Paths {{ public const string Api = "{value}"; }}\n'
        def user(name, head):
            return f'{head}\n[Route(Paths.Api)]\npublic class {name}Controller : Controller {{ [HttpGet("x")] public int X() => 1; }}\n'
        self.assertEqual(self.aspnet(
            a__Paths=paths("Shop", "enclosing"), b__Paths=paths("Other", "imported"), c__Paths=paths("Third", "third"),
            c__In=user("In", "using Other;\nnamespace Shop.Web;"),    # an enclosing namespace comes first
            c__Use=user("Use", "using Other;\nnamespace Elsewhere;"),  # then an imported one
            c__Near=user("Near", "namespace Elsewhere;"),              # then the closest folder
            d__Unsure=user("Unsure", "namespace Elsewhere;")), [
            "GET /enclosing/x c/In.cs:4",
            "GET /imported/x c/Use.cs:4",
            "GET /third/x c/Near.cs:3",
        ])

    def test_routes_aspnet_constant_of_a_base_or_an_outer_class(self):
        self.assertEqual(self.aspnet(
            Base='public abstract class Base : Controller { protected const string Prefix = "base"; }\n',
            Items='[Route(Prefix)]\npublic class ItemsController : Base { [HttpGet("a")] public int A() => 1; }\n',
            Outer='''public static class Outer
{
    const string Prefix = "outer";
    [Route(Prefix)]
    public class InnerController : Controller { [HttpGet("b")] public int B() => 1; }
}
'''), ["GET /base/a Items.cs:2", "GET /outer/b Outer.cs:5"])

    def test_routes_aspnet_minimal_apis_and_groups(self):
        self.assertEqual(self.aspnet(Program='''using Shop;
const string Root = "/api";
var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();
// app.MapGet("/commented", () => 1);
app.MapGet("/", () => "app.MapGet(\\"/quoted\\")");
app.MapGet<Item>("health/{id:int?}", async (int id) => { return Results.Ok(id); }).WithName("health");
app.MapMethods("/both", new[] { "GET", HttpMethods.Post }, () => 1);
app.MapGet(Computed(), () => 1);
var api = app.MapGroup(Root).RequireAuthorization();
var users = api.MapGroup("/users");
users.MapGet("/", () => 1);
users.MapPut("{**path}", () => 1).AllowAnonymous();
api.MapGroup("a").WithTags("a").MapGroup("b").MapDelete("c", () => 1);
if (app.Environment.IsDevelopment()) { var users = app.MapGroup("/dev"); users.MapPatch("x", () => 1); }
users.MapPost($"{Root}/new", () => 1);
app.MapGroup(Computed()).MapGet("lost", () => 1);
app.UseEndpoints(endpoints => { endpoints.MapGet("/old", () => 1); });
Local(api);
Around();
app.Run();
static void Local(RouteGroupBuilder group) => group.MapGet("local", () => 1);
void Around() { users.MapGet("around", () => 1); }
'''), ["GET / Program.cs:6", "DELETE /api/a/b/c Program.cs:14", "GET /api/local Program.cs:22",
      "GET /api/users Program.cs:12", "POST /api/users/api/new Program.cs:16",
      "GET /api/users/around Program.cs:23", "PUT /api/users/{path:path} Program.cs:13",
      "GET /both Program.cs:8", "POST /both Program.cs:8", "PATCH /dev/x Program.cs:15",
      "GET /health/{id} Program.cs:7", "GET /old Program.cs:18"])

    def test_routes_aspnet_minimal_apis_follow_the_group_into_methods(self):
        files = {
            "host__Program": '''var app = WebApplication.CreateBuilder(args).Build();
var api = app.MapGroup("/api").Versioned();
api.MapUsers().MapGet("extra", () => 1);
Orders.Map(api.MapGroup("orders"), path: "all");
new Files().Map(app);
app.MapGroup("/mod").MapModules();
Unknown(app.MapGroup(Settings.Path));
Lost.Map(app.MapGroup(Settings.Path));
mapper.Map(app.ToString());
''',
            "users__Users": '''namespace Shop.Users;
public static class Endpoints {
  public static RouteGroupBuilder Versioned(this RouteGroupBuilder group) { group.WithTags("x"); return group.MapGroup("v1"); }
  public static RouteGroupBuilder MapUsers(this IEndpointRouteBuilder routes) {
    var group = routes.MapGroup("users");
    group.MapGet("{id}", Get);
    return group;
  }
  static IResult Get(int id) { return Results.Ok(id); }
}
''',
            "users__Orders": '''static class Orders {
  internal static void Map(IEndpointRouteBuilder app, string path, string more = "/more") {
    app.MapGet(path, () => 1); app.MapGet(path + more, () => 1); }
}
class Files { public void Map(IEndpointRouteBuilder app) { app.MapGet("files", () => 1); } }
class Lost { public static void Map(IEndpointRouteBuilder app) { app.MapGet("lost", () => 1); } }
''',
            "users__Modules": '''interface IModule { void Add(IEndpointRouteBuilder app); }
class A : IModule { public void Add(IEndpointRouteBuilder app) => app.MapGet("a", () => 1); }
class B : IModule { void IModule.Add(IEndpointRouteBuilder app) => app.MapGet("b", () => 1); }
static class Modules {
  public static IApplicationBuilder MapModules(this WebApplication app, RouteGroupBuilder? group = null) {
    IEndpointRouteBuilder on = group is null ? app : group;
    foreach (var module in All()) { module.Add(on); }
    return app;
  }
}
''',
            "Shop__Tests__Users": '''class T { void Run() { var app = WebApplication.Create(); app.MapUsers(); app.MapGet("/test", () => 1); } }''',
        }
        expected = ["GET /api/v1/orders/all users/Orders.cs:3", "GET /api/v1/orders/all/more users/Orders.cs:3",
                    "GET /api/v1/users/extra host/Program.cs:3", "GET /api/v1/users/{id} users/Users.cs:6",
                    "GET /files users/Orders.cs:5", "GET /mod/a users/Modules.cs:2",
                    "GET /mod/b users/Modules.cs:3"]
        self.assertEqual(self.aspnet(**files), expected)
        # the group is looked up in the whole checkout, whichever part of it is read
        self.assertEqual(self.aspnet("host"), expected)
        self.assertEqual(self.aspnet("users"), [row for row in expected if " users/" in row])

    def test_routes_aspnet_minimal_api_modules_keep_to_their_server(self):
        module = '''namespace %s; class %s : IEndpoint { public void Map(IEndpointRouteBuilder app) { app.MapGet("%s", () => 1); } }'''
        host = '''var app = WebApplication.CreateBuilder(args).Build();
var group = app.MapGroup("/%s");
foreach (var one in app.Services.GetServices<IEndpoint>()) one.Map(group);'''
        self.assertEqual(self.aspnet(
            shop__Program=host % "shop", shop__Users=module % ("Shop", "Users", "users"),
            blog__Program=host % "blog", blog__Posts=module % ("Blog", "Posts", "posts"),
            lib__Alone=module % ("Lib", "Alone", "alone")),
            ["GET /blog/alone lib/Alone.cs:1", "GET /blog/posts blog/Posts.cs:1",
             "GET /shop/alone lib/Alone.cs:1", "GET /shop/users shop/Users.cs:1"])

    def test_routes_aspnet_minimal_api_path_that_is_not_certain_is_left_out(self):
        self.assertEqual(self.aspnet(
            Program='''var app = builder.BuildWithDefaults();
app.MapGroup("/api").Configure(Users.Map);
var group = app.MapGroup("/v1");
group = Pick(group);
group.MapGet("picked", () => 1);
Orders.Map(group);
foreach (var name in names) { app.MapGroup($"/{name}").MapGet("named", () => 1); }
app.MapGet(List, "list");
app.MapGet("/known", () => 1);
RouteGroupBuilder Pick(RouteGroupBuilder group) { return groups[0]; }''',
            Users='static class Users { public static void Map(RouteGroupBuilder g) { g.MapGet("users", () => 1); } }',
            Orders='static class Orders { public static void Map(RouteGroupBuilder g) { g.MapGet("orders", () => 1); } }',
            Found='class Found : IEndpoint { public void Map(IEndpointRouteBuilder b) { b.MapGet("found", () => 1); } }',
            Helpers='''static class Helpers { public static void MapGet(this WebApplication app, Delegate handler, string path = "") {
  app.MapGet(path, handler); } }'''),
            ["GET /known Program.cs:9"])

    def test_routes_aspnet_carter_modules(self):
        self.assertEqual(self.aspnet(
            Program='var app = WebApplication.CreateBuilder(args).Build();\napp.MapGroup("/api").MapCarter();',
            Users='''public class Users : CarterModule {
  public Users() : base("/users") { WithTags("Users"); }
  public override void AddRoutes(IEndpointRouteBuilder app) { app.MapGet("/{id}", (int id) => id); }
}
public class Home : ICarterModule { public void AddRoutes(IEndpointRouteBuilder app) => app.MapGet("/home", () => 1); }'''),
            ["GET /api/home Users.cs:5", "GET /api/users/{id} Users.cs:3"])

    def test_routes_aspnet_accept_verbs_and_other_constants(self):
        self.assertEqual(self.aspnet(
            Paths='''namespace Shop.Shared;
public static class Paths {
  public static readonly string Api = "/api", Items = Api + "/items";
  public static string Users => Api + "/users";
  public static string Orders { get; } = $"{Api}/orders";
  public static string Changes = "/changes";
}''',
            Items='''using static Shop.Shared.Paths;
[Route(Items)]
public class ItemsController {
  [AcceptVerbs("GET", "post", Route = "find")] public int Find() => 1;
  [AcceptVerbs("PUT"), Route("save")] public int Save() => 1;
  [AcceptVerbs("PATCH")] public int Edit() => 1;
  [HttpGet(Users)] public int ByUser() => 1;
  [HttpGet(Orders)] public int ByOrder() => 1;
  [HttpGet(Changes)] public int Changed() => 1;
}'''),
            ["PATCH /api/items Items.cs:6", "GET /api/items/find Items.cs:4", "POST /api/items/find Items.cs:4",
             "PUT /api/items/save Items.cs:5",
             "GET /api/orders Items.cs:8", "GET /api/users Items.cs:7"])

    def test_routes_aspnet_unknown_class_path_lists_only_absolute_paths(self):
        body = '{ [HttpGet("list")] public int List() => 1;\n[HttpGet("~/health")] public int Health() => 1; }\n'
        self.assertEqual(self.aspnet(
            Base="[Route(Paths.Api)]\npublic abstract class Base : Controller { }\n",
            Computed="public class ItemsController : Base " + body,
            Own='[AdminRoute("own")]\npublic class OwnController : Controller ' + body), [
            "GET /health Computed.cs:2",
            "GET /health Own.cs:3",
        ])

    def test_routes_aspnet_class_without_a_body_leaves_the_next_one_alone(self):
        self.assertEqual(self.aspnet(Items='''public class Marker;
public class Tag(string name) : Attribute;

[Route("items")]
public class ItemsController : Controller
{
    [HttpGet("all")]
    public IActionResult All() => Ok();
}
'''), ["GET /items/all Items.cs:8"])

    def test_routes_aspnet_async_action_names_and_generic_constraints(self):
        self.repo.write("src/ItemsController.cs", '''public interface IStore<T> where T : class
{
    T Get();
}

[Route("api/[controller]")]
public class ItemsController : Controller
{
    [HttpGet]
    [Route("[action]")]
    public IActionResult ListItemsAsync() => Ok();
}
''')
        self.repo.commit()
        out = os.path.join(self.t, "aspnet_async.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api/items/listitems", "src/ItemsController.cs:11"],
        ])

    def rails(self, routes, *more):
        """[(method, path, line)] of an app with this config/routes.rb and these other config files."""
        with tempfile.TemporaryDirectory() as t:
            for name, text in (("routes.rb", routes), *more):
                path = Path(t, "shop", "config", name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            out = os.path.join(t, "rails.json")
            r = tool("routes.py", t, ".", "--out", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            return [(m, p, loc.replace("shop/config/routes.rb:", "")) for m, p, loc in
                    json.loads(Path(out).read_text(encoding="utf-8"))]

    def rails_paths(self, body, *more):
        """The routes of these lines inside routes.draw, as "METHOD /path"."""
        return [f"{m} {p}" for m, p, _ in self.rails(f"Rails.application.routes.draw do\n{body}\nend\n", *more)]

    def test_routes_rails(self):
        self.assertEqual(self.rails("""\
Rails.application.routes.draw do
  root "home#index"
  get "/health", to: "health#show"
  namespace :api do
    resources :posts, only: [:index, :show] do
      resources :comments, only: [:create]
    end
  end
  resource :profile, only: [:update]
end
"""), [("GET", "/", "2"), ("GET", "/api/posts", "5"), ("GET", "/api/posts/:id", "5"),
       ("POST", "/api/posts/:post_id/comments", "6"), ("GET", "/health", "3"),
       ("PATCH", "/profile", "9"), ("PUT", "/profile", "9")])

    def test_routes_rails_resources(self):
        self.assertEqual(self.rails_paths("resources :people"), [
            "GET /people", "POST /people", "DELETE /people/:id", "GET /people/:id", "PATCH /people/:id",
            "PUT /people/:id", "GET /people/:id/edit", "GET /people/new"])
        self.assertEqual(self.rails_paths("resource :cart"), [
            "DELETE /cart", "GET /cart", "PATCH /cart", "POST /cart", "PUT /cart", "GET /cart/edit", "GET /cart/new"])
        self.assertEqual(self.rails_paths("""
  resources :categories, param: :slug, except: %i[new edit create update destroy] do
    resources :addresses, :only => :show, path: "places"
    member do
      get :preview
      post "publish" => "categories#publish"
    end
    collection { get :search }
    get :feed, on: :collection
    get "stats"                      # neither member nor collection: Rails nests it
    resource :status, only: [:show] do
      put :reset
    end
    namespace(:admin) { get "log" }
    root to: "categories#home"
  end
  resources :photos, :videos, only: [:index] do
    get "tags", on: :member
  end"""), [
            "GET /categories", "GET /categories", "GET /categories/:category_slug/admin/log", "GET /categories/:category_slug/places/:id",
            "GET /categories/:category_slug/stats", "GET /categories/:category_slug/status",
            "PUT /categories/:category_slug/status/reset", "GET /categories/:slug", "GET /categories/:slug/preview",
            "POST /categories/:slug/publish", "GET /categories/feed", "GET /categories/search",
            "GET /photos", "GET /photos/:id/tags", "GET /videos", "GET /videos/:id/tags"])

    def test_routes_rails_scopes_and_optional_parts(self):
        self.assertEqual(self.rails_paths("""
  scope "/v1", module: "v1" do
    get "a" => "x#a", as: :a
    scope(path: "deep", only: :index) { resources :items }
  end
  namespace :admin, path: "manage", constraints: { host: /admin\\.(a|b)/ } do
    match "sync", via: %i[get post], to: "sync#run"
    match "any" => "sync#any", via: :all
  end
  scope "(:locale)", locale: /en|nl/ do
    get "about(.:format)", to: "pages#about"
  end
  constraints(lambda do |req|
    req.host == "x"
  end) do
    get "c", to: redirect { |params, req| "/d" }, as: :c
  end
  with_options to: "streaming#index" do
    get "/streaming/(*any)"
  end
  authenticated :user do
    get("/top(/:length)", to: "topics#top") if Rails.env.production?
  end
  resources :posts, shallow: true, only: :show do
    resources :comments, only: [:index, :show]
  end"""), [
            "GET /:locale/about", "GET /about", "GET /c", "GET /comments/:id", "ANY /manage/any", "GET /manage/sync",
            "POST /manage/sync", "GET /posts/:id", "GET /posts/:post_id/comments", "GET /streaming",
            "GET /streaming/*any", "GET /top", "GET /top/:length", "GET /v1/a", "GET /v1/deep/items"])

    def test_routes_rails_leaves_out_what_it_cannot_tell(self):
        self.assertEqual(self.rails_paths("""
  # get "/commented"
=begin
  get "/blocked"
=end
  devise_for :users
  mount Sidekiq::Web => "/sidekiq"
  get PATH, to: "a#b"
  get "/#{prefix}/x", to: "a#b"
  %w[one two].each do |page|
    get page
    get "/in_a_loop"
  end
  with_options only: :index do
    resources :unknown_actions
  end
  concern :searchable, Search::Routes.new
  scope path: PREFIX do
    get "/unknown_prefix"
  end
  resources :items, only: ACTIONS, concerns: [:searchable, :undeclared] do
    get "known", on: :member
  end
  resources :users, only: [:show], path_names: { edit: "change" }
  match "no_method" => "a#b"
  if Rails.env.development?
    get "/dev"
  else
    get "/live"
  end
  direct(:home) { "https://example.com" }
  get "/last" """), ["GET /dev", "GET /items/:id/known", "GET /last", "GET /live", "GET /users/:id"])
        self.assertEqual(self.rails('Blog::Engine.routes.draw do\n  get "/posts"\nend\n'), [])

    def test_routes_rails_concerns(self):
        rows = self.rails("""\
Rails.application.routes.draw do
  concern :likeable do
    post :like, on: :member
    resources :likes, only: :index
  end
  concern(:filterable) { get "filter", on: :collection }
  concern :everything do |options|
    concerns :likeable, :filterable
    get options[:path]
  end
  resources :posts, only: [], concerns: :likeable
  namespace :admin do
    resources :pages, :notes, only: [], concerns: %i[filterable]
    resource :site, only: [] do
      concerns [:everything], path: "x"
    end
  end
  draw :shared
  resources :songs, only: [], concerns: :shared
end
""", ("routes/shared.rb", "concern :shared do\n  get :drawn, on: :collection\nend\n"))
        self.assertEqual(rows, [
            ("GET", "/admin/notes/filter", "6"), ("GET", "/admin/pages/filter", "6"),
            ("GET", "/admin/site/filter", "6"), ("POST", "/admin/site/like", "3"), ("GET", "/admin/site/likes", "4"),
            ("POST", "/posts/:id/like", "3"), ("GET", "/posts/:post_id/likes", "4"),
            ("GET", "/songs/drawn", "shop/config/routes/shared.rb:2")])

    def test_routes_rails_drawn_files_and_api_only_apps(self):
        routes = """
  scope(:v1) { draw :api }
  namespace :v2 do
    draw(:api)
  end
  draw :missing
  draw "../../../outside" """
        # a file that draws itself ends too; line numbers are the drawn file's own
        api = ("routes/api.rb", "resources :orders, only: :index\nresources :notes, except: %i[create update destroy]\ndraw :api\n")
        settings = ("application.rb", "module Shop\n  class Application < Rails::Application\n    config.api_only = true\n  end\nend\n")
        paths = ["GET /v1/notes", "GET /v1/notes/:id", "GET /v1/orders", "GET /v2/notes", "GET /v2/notes/:id", "GET /v2/orders"]
        forms = [f"GET /{v}/notes/{form}" for v in ("v1", "v2") for form in (":id/edit", "new")]
        self.assertEqual(self.rails_paths(routes, api, settings), paths)
        self.assertCountEqual(self.rails_paths(routes, api), paths + forms)
        self.assertIn(("GET", "/v1/orders", "shop/config/routes/api.rb:1"),
                      self.rails("Rails.application.routes.draw do\n  scope(:v1) { draw :api }\nend\n", api))
        # only: names a form page, so even an API app serves it
        self.assertEqual(self.rails_paths("resources :tokens, only: [:new]", settings), ["GET /tokens/new"])

    def test_routes_nestjs_controllers(self):
        users = '''import { Controller, Delete, Get } from '@nestjs/common';

@Controller('users')
export class UsersController {
  @Get()
  findAll() {}

  @Get(':id')
  findOne() {}

  @Delete(':id')
  remove() {}
}
'''
        articles = '''import { All, ApiResponse, Controller, Param, Patch, Post } from '@nestjs/common';

@Controller({ path: 'articles' })
export class ArticlesController {
  // @Get('/commented')
  @Post(':slug/comments')
  @ApiResponse({ status: 201, type: Object })
  async addComment(@Param('slug') slug: string) {}
  @All('share')
  share() {}
  @Patch(BASE + '/computed')
  computed() {}
}
'''
        self.repo.write("src/users/users.controller.ts", users)
        self.repo.write("src/articles/articles.controller.ts", articles)
        self.repo.write("src/dynamic/dynamic.controller.ts", "const PREFIX = 'x';\n@Controller(PREFIX)\n"
                        "export class DynamicController {\n  @Get()\n  list() {}\n}\n")
        self.repo.write("src/main.ts", "app.setGlobalPrefix('api');\n")
        self.repo.write("b/users.controller.ts", users)
        self.repo.write("b/main.ts", "app.setGlobalPrefix('api');\napp.setGlobalPrefix('v2');\n")
        self.repo.commit()
        out = os.path.join(self.t, "nest.json")
        r = tool("routes.py", self.repo.root, "src", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertCountEqual(rows, [
            ["GET", "/api/users", "src/users/users.controller.ts:6"],
            ["GET", "/api/users/:id", "src/users/users.controller.ts:9"],
            ["DELETE", "/api/users/:id", "src/users/users.controller.ts:12"],
            ["POST", "/api/articles/:slug/comments", "src/articles/articles.controller.ts:8"],
            ["ANY", "/api/articles/share", "src/articles/articles.controller.ts:10"],
        ])
        out = os.path.join(self.t, "nest-two-prefixes.json")
        r = tool("routes.py", self.repo.root, "b", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertCountEqual(rows, [
            ["GET", "/users", "b/users.controller.ts:6"],
            ["GET", "/users/:id", "b/users.controller.ts:9"],
            ["DELETE", "/users/:id", "b/users.controller.ts:12"],
        ])

    def test_routes_nestjs_path_lists_wrapped_args_and_computed_options(self):
        lists = (
            "import { Controller, Get } from '@nestjs/common';\n\n"
            "@Controller({ path: ['lists', 'items'] })\n"
            "export class ListsController {\n"
            "  @Get(['/a', '/b'])\n"
            "  pair() {}\n"
            "  @Get(\n"
            "    ':organizationId/projects/:projectId',\n"
            "  )\n"
            "  wrapped() {}\n"
            "}\n"
        )
        shorthand = ("import { Controller, Get } from '@nestjs/common';\n\n"
                     "@Controller({ path, host: 'x' })\n"
                     "export class ShorthandController {\n  @Get()\n  list() {}\n}\n")
        computed = ("import { Controller, Get } from '@nestjs/common';\n\n"
                    "@Controller({ path: 'users/' + VERSION })\n"
                    "export class ComputedController {\n  @Get()\n  list() {}\n}\n")
        self.repo.write("lists/lists.controller.ts", lists)
        self.repo.write("lists/shorthand.controller.ts", shorthand)
        self.repo.write("lists/computed.controller.ts", computed)
        self.repo.commit()
        out = os.path.join(self.t, "nest-lists.json")
        r = tool("routes.py", self.repo.root, "lists", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertCountEqual(rows, [
            ["GET", "/lists/a", "lists/lists.controller.ts:6"],
            ["GET", "/lists/b", "lists/lists.controller.ts:6"],
            ["GET", "/items/a", "lists/lists.controller.ts:6"],
            ["GET", "/items/b", "lists/lists.controller.ts:6"],
            ["GET", "/lists/:organizationId/projects/:projectId", "lists/lists.controller.ts:10"],
            ["GET", "/items/:organizationId/projects/:projectId", "lists/lists.controller.ts:10"],
        ])

    def test_routes_nestjs_global_prefix_with_trailing_comma(self):
        self.repo.write("prefixed/main.ts", "app.setGlobalPrefix(\n  'api',\n);\n")
        self.repo.write("prefixed/users.controller.ts", "import { Controller, Get } from '@nestjs/common';\n\n"
                        "@Controller('users')\nexport class UsersController {\n  @Get()\n  list() {}\n}\n")
        self.repo.commit()
        out = os.path.join(self.t, "nest-prefix-comma.json")
        r = tool("routes.py", self.repo.root, "prefixed", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertCountEqual(rows, [["GET", "/api/users", "prefixed/users.controller.ts:6"]])

    def test_routes_laravel_web_group(self):
        path = "app/Http/routes.php"
        self.repo.write(path, '''<?php
Route::group(['middleware' => ['web']], function () {
    Route::get('/', function () {});
    Route::post(
        "task", 'TaskController@store');
    Route::delete('/task/{id}', function ($id) {});
    // Route::get('comment', 'Controller');
    /* Route::post("example", 'Controller'); */
    $example = "Route::get('fake', 'Controller');";
    Route::get('/base/' . $id, 'Controller');
    Route::get("/$name", 'Controller');
    Route::group(['prefix' => 'api'], function () {
        Route::get('hidden', function () {});
    });
});
Route::prefix('admin')->group(function () {
    Route::post('hidden', 'Controller');
});
Route::patch('task/{id}', 'TaskController@update');
''')
        self.repo.write("vendor/app/Http/routes.php", "<?php Route::get('/vendor', 'Controller');")
        self.repo.write("example.php", "<?php Route::get('/other', 'Controller');")
        self.repo.commit()
        out = os.path.join(self.t, "laravel.json")
        r = tool("routes.py", self.repo.root, ".", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertCountEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/", path + ":3"], ["POST", "/task", path + ":4"],
            ["DELETE", "/task/{id}", path + ":6"], ["PATCH", "/task/{id}", path + ":19"]])

    def test_routes_laravel_web_and_api_files(self):
        self.repo.write("routes/web.php", '''<?php
use App\\Http\\Controllers\\HomeController;
use App\\Http\\Controllers\\TaskController;
use Illuminate\\Support\\Facades\\Route;

Route::get('/', [HomeController::class, 'index']);
Route::middleware(['auth'])->group(function () {
    Route::post('/tasks', [TaskController::class, 'store']);
});
Route::prefix('admin')->group(function () {
    Route::get('/hidden', [HomeController::class, 'index']);
});
''')
        self.repo.write("routes/api.php", '''<?php
use App\\Http\\Controllers\\TaskController;
use Illuminate\\Http\\Request;
use Illuminate\\Support\\Facades\\Route;

Route::get('/', fn () => ['ok' => true]);
Route::get('/user', fn (Request $request) => $request->user());
Route::middleware('auth:sanctum')->group(function () {
    Route::delete('/tasks/{task}', [TaskController::class, 'destroy']);
});
Route::group(['prefix' => 'v2'], function () {
    Route::get('/hidden', [TaskController::class, 'index']);
});
''')
        self.repo.write("vendor/laravel/routes/api.php", "<?php Route::get('/vendor', fn () => null);")
        self.repo.commit()
        out = os.path.join(self.t, "laravel_web_api.json")
        r = tool("routes.py", self.repo.root, ".", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertCountEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/", "routes/web.php:6"],
            ["POST", "/tasks", "routes/web.php:8"],
            ["GET", "/api", "routes/api.php:6"],
            ["GET", "/api/user", "routes/api.php:7"],
            ["DELETE", "/api/tasks/{task}", "routes/api.php:9"],
        ])

    def test_routes_with_router_prefixes(self):
        self.repo.write("api/main.py", "from fastapi import FastAPI\napp = FastAPI()\n"
                        "app.include_router(items.router, prefix='/v1')\n@app.get('/health')\ndef h(): ...\n")
        self.repo.write("api/items.py", "from fastapi import APIRouter\nrouter = APIRouter(prefix='/items')\n"
                        "@router.post('/{key}')\ndef put(key): ...\n"
                        "@router.api_route('/{key}/meta', methods=['GET', 'POST'])\ndef meta(key): ...\n")
        out = os.path.join(self.t, "routes.json")
        r = tool("routes.py", self.repo.root, "api", "--prefix", "app/", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertIn(["GET", "/health", "app/api/main.py:4"], rows)
        self.assertIn(["POST", "/v1/items/{key}", "app/api/items.py:3"], rows)
        self.assertIn(["GET", "/v1/items/{key}/meta", "app/api/items.py:5"], rows)
        self.assertIn(["POST", "/v1/items/{key}/meta", "app/api/items.py:5"], rows)

    def test_routes_next(self):
        self.repo.write("app/api/users/[id]/route.ts", "\nexport async function GET() {}")
        self.repo.write("app/(shop)/api/cart/route.ts", "export const POST = addItem;")
        self.repo.write("app/api/auth/[...nextauth]/route.ts", 'export { GET, POST } from "./auth";')
        self.repo.write("pages/api/health.ts", "export default function handler() {}")
        out = os.path.join(self.t, "next.json")
        r = tool("routes.py", self.repo.root, ".", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api/auth/{nextauth:path}", "app/api/auth/[...nextauth]/route.ts:1"],
            ["POST", "/api/auth/{nextauth:path}", "app/api/auth/[...nextauth]/route.ts:1"],
            ["POST", "/api/cart", "app/(shop)/api/cart/route.ts:1"],
            ["ANY", "/api/health", "pages/api/health.ts:1"],
            ["GET", "/api/users/{id}", "app/api/users/[id]/route.ts:2"],
        ])

    def test_routes_next_in_monorepo(self):
        self.repo.write("apps/web/src/app/(team)/items/[id]/route.ts", """\
// export function GET() {}
const sample = `export const POST = f`;
export function PUT() {}
export {
  save as PATCH, GET as helper, type POST
} from './handlers';
export const DELETE = remove;
""")
        self.repo.write("apps/web/src/pages/api/posts/[id]/index.js", "/* export default x */\nexport default read;")
        self.repo.write("apps/web/src/pages/api/index.ts", "export { handler as default };")
        self.repo.write("apps/web/src/app/route.js", "export const { GET, POST } = handlers;")
        self.repo.write("apps/web/pages/api/helper.ts", "export function GET() {}")
        self.repo.write("apps/web/pages/home.tsx", "export default Home;")
        self.repo.write("apps/web/app/page.tsx", "export default Page;")
        self.repo.write("apps/web/app/_shared/route.ts", "export const GET = read;")
        self.repo.write("apps/web/.next/server/app/route.js", "export const GET = read;")
        self.repo.write("apps/other/route.ts", "export const GET = read;")
        out = os.path.join(self.t, "next.json")
        r = tool("routes.py", self.repo.root, "apps", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        route = "apps/web/src/app/(team)/items/[id]/route.ts:"
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/", "apps/web/src/app/route.js:1"],
            ["POST", "/", "apps/web/src/app/route.js:1"],
            ["ANY", "/api", "apps/web/src/pages/api/index.ts:1"],
            ["ANY", "/api/posts/{id}", "apps/web/src/pages/api/posts/[id]/index.js:2"],
            ["DELETE", "/items/{id}", route + "7"],
            ["PATCH", "/items/{id}", route + "4"],
            ["PUT", "/items/{id}", route + "3"],
        ])

    def test_routes_next_optional_catch_all(self):
        self.repo.write("app/api/[[...route]]/route.ts", "export const GET = read;")
        self.repo.write("pages/api/files/[[...tail]].ts", "export default read;")
        out = os.path.join(self.t, "next.json")
        r = tool("routes.py", self.repo.root, ".", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertCountEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api", "app/api/[[...route]]/route.ts:1"],
            ["GET", "/api/{route:path}", "app/api/[[...route]]/route.ts:1"],
            ["ANY", "/api/files", "pages/api/files/[[...tail]].ts:1"],
            ["ANY", "/api/files/{tail:path}", "pages/api/files/[[...tail]].ts:1"],
        ])

    def test_routes_next_optional_catch_all_at_the_root(self):
        self.repo.write("app/(site)/[[...slug]]/route.ts", "export const GET = read;")
        out = os.path.join(self.t, "next.json")
        r = tool("routes.py", self.repo.root, ".", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertCountEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/", "app/(site)/[[...slug]]/route.ts:1"],
            ["GET", "/{slug:path}", "app/(site)/[[...slug]]/route.ts:1"],
        ])

    def test_routes_next_app_named_project(self):
        self.repo.write("apps/app/package.json", "{}")
        self.repo.write("apps/app/app/api/chat/route.ts", "export const POST = send;")
        self.repo.write("apps/app/app/app/api/chat/route.ts", "export const GET = read;")
        self.repo.write("apps/app/src/app/api/health/route.ts", "export const GET = read;")
        self.repo.write("apps/app/route.ts", "export const GET = read;")
        out = os.path.join(self.t, "next.json")
        r = tool("routes.py", self.repo.root, "apps", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertCountEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["POST", "/api/chat", "apps/app/app/api/chat/route.ts:1"],
            ["GET", "/app/api/chat", "apps/app/app/app/api/chat/route.ts:1"],
            ["GET", "/api/health", "apps/app/src/app/api/health/route.ts:1"],
        ])

    def test_routes_express_mounted_routers(self):
        self.repo.write("web/main.ts", "import users from './users';\n"
                        "const local = express.Router();\n"
                        "app.use('/api', users);\n"
                        "app.use('/v2', users);\n"
                        "app.use('/local', local);\n"
                        "local.post('/items', handler);\n"
                        "app.get('/health', handler);\n")
        self.repo.write("web/users.ts", "const router = express.Router();\n"
                        "router.get('/users', handler);\n"
                        "export default router;\n")
        self.repo.write("web/other.js", "const router = express.Router();\n"
                        "router.get('/other', handler);\n")
        out = os.path.join(self.t, "express.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertEqual(rows, [
            ["GET", "/api/users", "web/users.ts:2"],
            ["GET", "/health", "web/main.ts:7"],
            ["POST", "/local/items", "web/main.ts:6"],
            ["GET", "/other", "web/other.js:2"],
            ["GET", "/v2/users", "web/users.ts:2"],
        ])

    def test_routes_express_commonjs_mount(self):
        self.repo.write("web/main.js", "const api = require('./api');\n"
                        "app.use('/api', api);\n")
        self.repo.write("web/api/index.js", "const router = express.Router();\n"
                        "router.get('/status', handler);\n"
                        "module.exports = router;\n")
        out = os.path.join(self.t, "express.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")),
                         [["GET", "/api/status", "web/api/index.js:2"]])

    def test_routes_express_mount_forms(self):
        self.repo.write("web/main.js", "const admin = require('./admin');\n"
                        "const local = require('express').Router();\n"
                        "app.use('/admin', requireAdmin, admin);\n"
                        "app.use('/local', local);\n"
                        "local.get('/ping', handler);\n")
        self.repo.write("web/admin.js", "const router = express.Router({ mergeParams: true });\n"
                        "router.delete('/cache', handler);\n"
                        "module.exports = router;\n")
        out = os.path.join(self.t, "express.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["DELETE", "/admin/cache", "web/admin.js:2"],
            ["GET", "/local/ping", "web/main.js:5"],
        ])

    def test_routes_express_balanced_use_scanner(self):
        self.repo.write("web/main.js",
                        "const api = require('./api');\n"
                        "const admin = require('./admin');\n"
                        "const docs = require('./docs');\n"
                        "const nested = require('./nested');\n"
                        "app.use('/api', auth, /* :) */ api);\n"
                        "app.use('/admin', only(/[)]/), admin);\n"
                        "app.use('/docs', auth, docs,);\n"
                        "app.use('/nested', wrap({ a: [1, 2], b: ')' }), // )\n"
                        "  nested);\n"
                        "app.use('/dyn', makeRouter());\n"
                        "app.use('/bad', a b);\n")
        self.repo.write("web/api.js", "const router = express.Router();\nrouter.get('/ok', h);\nmodule.exports = router;\n")
        self.repo.write("web/admin.js", "const router = express.Router();\nrouter.get('/stats', h);\nmodule.exports = router;\n")
        self.repo.write("web/docs.js", "const router = express.Router();\nrouter.get('/index', h);\nmodule.exports = router;\n")
        self.repo.write("web/nested.js", "const router = express.Router();\nrouter.get('/deep', h);\nmodule.exports = router;\n")
        out = os.path.join(self.t, "express-balanced.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/admin/stats", "web/admin.js:2"],
            ["GET", "/api/ok", "web/api.js:2"],
            ["GET", "/docs/index", "web/docs.js:2"],
            ["GET", "/nested/deep", "web/nested.js:2"],
        ])

    def test_routes_express_skips_commented_out_multiline_mount(self):
        self.repo.write("web/main.js",
                        "const old = require('./old');\n"
                        "const api = require('./api');\n"
                        "// app.use('/old', auth({\n"
                        "//   strict: true\n"
                        "// }), old);\n"
                        "app.use('/api', api);\n")
        self.repo.write("web/old.js", "const router = express.Router();\nrouter.get('/gone', h);\nmodule.exports = router;\n")
        self.repo.write("web/api.js", "const router = express.Router();\nrouter.get('/ok', h);\nmodule.exports = router;\n")
        out = os.path.join(self.t, "express-commented-mount.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertIn(["GET", "/api/ok", "web/api.js:2"], rows)
        self.assertFalse(any(path.startswith("/old") for _, path, _ in rows))

    def test_routes_express_skips_regex_and_division_before_mount(self):
        self.repo.write("web/main.js",
                        "const api = require('./api');\n"
                        "const trim = s => s.replace(/\\/*$/, '');\n"
                        "const esc = s => s.replace(/`/g, '');\n"
                        "const quotes = /['\"]/;\n"
                        "const cls = /[/*`]/;\n"
                        "const r = a / b;\n"
                        "app.use('/api', api);\n")
        self.repo.write("web/api.js", "const router = express.Router();\nrouter.get('/ok', h);\nmodule.exports = router;\n")
        out = os.path.join(self.t, "express-regex-outer.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8")), [
            ["GET", "/api/ok", "web/api.js:2"],
        ])

    def test_routes_django_urlconfs(self):
        self.repo.write("web/mysite/urls.py",
                        "from django.urls import include, path\n"
                        "from polls import views as poll_views\n"
                        "\n"
                        "urlpatterns = [\n"
                        "    path('', poll_views.home),\n"
                        "    path('polls/', include('polls.urls')),\n"
                        "    path('api/', include([\n"
                        "        path('v1/', include(('polls.api_urls', 'api'), namespace='v1')),\n"
                        "    ])),\n"
                        "]\n")
        self.repo.write("web/polls/__init__.py", "")
        self.repo.write("web/polls/urls.py",
                        "from django.contrib.flatpages import views as flat\n"
                        "from django.urls import path, re_path\n"
                        "from django.views.decorators.csrf import csrf_exempt\n"
                        "from . import views\n"
                        "\n"
                        "urlpatterns = [\n"
                        "    path('<int:pk>/', views.detail, name='detail'),\n"
                        "    path(\n"
                        "        '<int:pk>/vote/',\n"
                        "        csrf_exempt(views.vote),\n"
                        "    ),\n"
                        "    re_path(r'^archive/(?P<year>[0-9]{4})/$', views.archive),\n"
                        "    path('pages/<path:url>', flat.flatpage),\n"
                        "    re_path(r'^legacy/(\\d+)/((?:a|b)+)/$', views.archive),\n"
                        "    re_path(r'^[a-z-]+/[\\w.-]+/team/$', views.archive),\n"
                        "]\n"
                        "urlpatterns += [path('', views.home)]\n")
        self.repo.write("web/polls/api_urls.py",
                        "from django.urls import path\n"
                        "from .views import ResultsView\n"
                        "\n"
                        "urlpatterns = [path('results/<int:pk>/', ResultsView.as_view())]\n")
        self.repo.write("web/polls/views.py",
                        "from django.views import View\n"
                        "from django.views.decorators.http import require_POST, require_http_methods\n"
                        "\n"
                        "def home(request): ...\n"
                        "\n"
                        "@require_http_methods(['GET', 'POST'])\n"
                        "def detail(request, pk): ...\n"
                        "\n"
                        "@require_POST\n"
                        "def vote(request, pk): ...\n"
                        "\n"
                        "def archive(request, year): ...\n"
                        "\n"
                        "class ResultsView(View):\n"
                        "    def get(self, request, pk): ...\n"
                        "    def delete(self, request, pk): ...\n")
        self.repo.write("web/polls/test_urls.py",
                        "from django.urls import path\nurlpatterns = [path('ignored/', lambda r: None)]\n")
        out = os.path.join(self.t, "django-routes.json")
        r = tool("routes.py", self.repo.root, "web", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertIn(["ANY", "/", "web/polls/views.py:4"], rows)
        self.assertIn(["GET", "/polls/{pk}/", "web/polls/views.py:7"], rows)
        self.assertIn(["POST", "/polls/{pk}/", "web/polls/views.py:7"], rows)
        self.assertIn(["POST", "/polls/{pk}/vote/", "web/polls/views.py:10"], rows)
        self.assertIn(["ANY", "/polls/archive/{year}/", "web/polls/views.py:12"], rows)
        self.assertIn(["ANY", "/polls/pages/{url:path}", "web/polls/urls.py:13"], rows)  # a view outside the folder
        self.assertIn(["ANY", "/polls/legacy/{}/{}/", "web/polls/views.py:12"], rows)   # groups without a name
        self.assertIn(["ANY", "/polls/{}/{}/team/", "web/polls/views.py:12"], rows)   # a pattern without groups
        self.assertIn(["ANY", "/polls/", "web/polls/views.py:4"], rows)
        self.assertIn(["GET", "/api/v1/results/{pk}/", "web/polls/views.py:14"], rows)
        self.assertIn(["DELETE", "/api/v1/results/{pk}/", "web/polls/views.py:14"], rows)
        self.assertEqual(len(rows), 11, rows)  # nothing without its include() prefix, nothing from test_urls.py

    def test_routes_go_servers(self):
        self.repo.write(
            "srv/nethttp.go",
            'package main\nfunc main() {\n'
            '\thttp.HandleFunc("/health", health)\n'
            '\thttp.HandleFunc("POST /webhooks", hook)\n'
            '}\n',
        )
        self.repo.write(
            "srv/gin_echo.go",
            'package main\nfunc mount(r *gin.Engine) {\n'
            '\tapi := r.Group("/api")\n'
            '\tv1 := api.Group("/v1")\n'
            '\tv1.GET("/orders", listOrders)\n'
            '\tv1.POST("/orders", createOrder)\n'
            '}\n',
        )
        self.repo.write(
            "srv/chi.go",
            'package main\nfunc routes(r chi.Router) {\n'
            '\tr.Route("/items", func(r chi.Router) {\n'
            '\t\tr.Get("/{id}", getItem)\n'
            '\t\tr.Delete("/{id}", deleteItem)\n'
            '\t})\n'
            '\tr.Mount("/admin", adminRouter())\n'
            '}\n'
            'func adminRouter() chi.Router {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Get("/users", listUsers)\n'
            '\treturn r\n'
            '}\n',
        )
        self.repo.write(
            "srv/client.go",
            'package main\nfunc call(c *gin.Context, client *http.Client) {\n'
            '\thttp.Get("https://example.invalid/ping")\n'
            '\tclient.Post("https://example.invalid/events", "application/json", nil)\n'
            '\tc.Get("user")\n'
            '}\n',
        )
        self.repo.write(
            "srv/mux.go",
            'package main\nfunc routes(r *mux.Router) {\n'
            '\tr.HandleFunc("/orders", createOrder).Methods("POST")\n'
            '\tr.HandleFunc("/orders/{id}", order).Methods(http.MethodPut, "DELETE")\n'
            '}\n',
        )
        self.repo.write(
            "srv/vendor/github.com/acme/kit/kit.go",
            'package kit\nfunc init() { http.HandleFunc("/vendored", nil) }\n',
        )
        self.repo.write(
            "srv/routes_test.go",
            'package main\nfunc TestX() { http.HandleFunc("/ignored", nil) }\n',
        )
        # Go 1.22 patterns through Handle; a Handle with no method on a folder mounts another handler
        self.repo.write(
            "srv/servemux.go",
            'package main\nfunc routes(mux *http.ServeMux) {\n'
            '\tmux.Handle("GET /reader/token", auth(token))\n'
            '\tmux.Handle("/v1/", api.NewHandler())\n'
            '\tmux.HandleFunc("GET /{$}", home)\n'
            '\tmux.HandleFunc("GET /files/{path...}", files)\n'
            '}\n',
        )
        # a Go test-helper package serves fixtures, not the product
        self.repo.write(
            "srv/servertest/fixture.go",
            'package servertest\nfunc New() { mux.HandleFunc("GET /feed.xml", feed) }\n',
        )
        self.repo.write(
            "srv/apis/base.go",
            'package apis\nfunc register() {\n'
            '\tapiGroup := pbRouter.Group("/api")\n'
            '\tbindCollectionApi(app, apiGroup)\n}\n',
        )
        self.repo.write(
            "srv/apis/collection.go",
            'package apis\nfunc bindCollectionApi(app core.App, rg *router.RouterGroup[*core.RequestEvent]) {\n'
            '\tsubGroup := rg.Group("/collections")\n'
            '\tsubGroup.GET("", collectionsList)\n'
            '\tsubGroup.GET("/{collection}", collectionView)\n'
            '\tapp.GET("/health", health)\n}\n',
        )
        out = os.path.join(self.t, "go-routes.json")
        r = tool("routes.py", self.repo.root, "srv", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertEqual([row for row in rows if row[2].startswith("srv/apis/")], [
            ["GET", "/api/collections", "srv/apis/collection.go:4"],
            ["GET", "/api/collections/{collection}", "srv/apis/collection.go:5"],
            ["GET", "/health", "srv/apis/collection.go:6"],
        ])
        self.assertIn(["GET", "/health", "srv/nethttp.go:3"], rows)
        self.assertIn(["POST", "/webhooks", "srv/nethttp.go:4"], rows)
        self.assertIn(["GET", "/api/v1/orders", "srv/gin_echo.go:5"], rows)
        self.assertIn(["POST", "/api/v1/orders", "srv/gin_echo.go:6"], rows)
        self.assertIn(["GET", "/items/{id}", "srv/chi.go:4"], rows)
        self.assertIn(["DELETE", "/items/{id}", "srv/chi.go:5"], rows)
        self.assertIn(["GET", "/admin/users", "srv/chi.go:11"], rows)
        self.assertIn(["POST", "/orders", "srv/mux.go:3"], rows)
        self.assertNotIn(["GET", "/orders", "srv/mux.go:3"], rows)
        self.assertIn(["PUT", "/orders/{id}", "srv/mux.go:4"], rows)
        self.assertIn(["DELETE", "/orders/{id}", "srv/mux.go:4"], rows)
        self.assertNotIn(["GET", "/orders/{id}", "srv/mux.go:4"], rows)
        self.assertFalse(any(p == "/ignored" for _, p, _ in rows))
        self.assertFalse(any(p == "/vendored" for _, p, _ in rows))
        self.assertFalse(any(loc.startswith("srv/client.go:") for _, _, loc in rows))
        self.assertIn(["GET", "/reader/token", "srv/servemux.go:3"], rows)
        self.assertFalse(any(loc == "srv/servemux.go:4" for _, _, loc in rows))
        self.assertIn(["GET", "/", "srv/servemux.go:5"], rows)
        self.assertIn(["GET", "/files/{path}", "srv/servemux.go:6"], rows)
        self.assertFalse(any(loc.startswith("srv/servertest/") for _, _, loc in rows))

    def test_routes_chi_nested_and_cross_package_mounts(self):
        self.repo.write(
            "srv/cmd/server/main.go",
            'package main\nfunc main() {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Mount("/api", apiRouter())\n'
            '\tr.Mount("/admin", admin.NewRouter())\n'
            '}\n'
            'func apiRouter() chi.Router {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Get("/status", status)\n'
            '\tr.Mount("/users", usersRouter())\n'
            '\treturn r\n'
            '}\n'
            'func usersRouter() chi.Router {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Get("/{id}", getUser)\n'
            '\treturn r\n'
            '}\n'
            'func admi() chi.Router {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Get("/oops", oops)\n'
            '\treturn r\n'
            '}\n',
        )
        self.repo.write(
            "srv/billing/router.go",
            'package billing\nfunc mount(r chi.Router) {\n'
            '\tr.Mount("/billing", routes())\n'
            '}\n'
            'func routes() chi.Router {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Get("/invoices", listInvoices)\n'
            '\treturn r\n'
            '}\n',
        )
        self.repo.write(
            "srv/accounts/router.go",
            'package accounts\nfunc routes() chi.Router {\n'
            '\tr := chi.NewRouter()\n'
            '\tr.Get("/me", me)\n'
            '\treturn r\n'
            '}\n',
        )
        out = os.path.join(self.t, "go-chi-nested.json")
        r = tool("routes.py", self.repo.root, "srv", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertIn(["GET", "/api/status", "srv/cmd/server/main.go:9"], rows)
        self.assertIn(["GET", "/api/users/{id}", "srv/cmd/server/main.go:15"], rows)
        self.assertIn(["GET", "/billing/invoices", "srv/billing/router.go:7"], rows)
        self.assertIn(["GET", "/me", "srv/accounts/router.go:4"], rows)
        self.assertNotIn(["GET", "/billing/me", "srv/accounts/router.go:4"], rows)
        self.assertIn(["GET", "/oops", "srv/cmd/server/main.go:20"], rows)
        self.assertNotIn(["GET", "/admin/oops", "srv/cmd/server/main.go:20"], rows)

    def test_brief_catches_double_ownership(self):
        areas = {"map": self.map, "checkout": self.repo.root, "out": os.path.join(self.t, "briefs"),
                 "slices": os.path.join(self.t, "slices"), "areas": {
                     "one": {"app": "src/", "own": ["src/"]},
                     "two": {"app": "src/", "own": ["src/b.py"]}}}
        path = os.path.join(self.t, "areas.json")
        Path(path).write_text(json.dumps(areas), encoding="utf-8")
        r = tool("brief.py", path)
        self.assertEqual(r.returncode, 1)
        self.assertIn("OWNED TWICE src/b.py", r.stdout)
        # two areas for two code files: more than the depth suggests, so it says so
        self.assertIn("MORE AREAS THAN SUGGESTED: 2 code areas where depth standard suggests at most 1", r.stdout)
        brief = Path(self.t, "briefs", "one.md").read_text(encoding="utf-8")
        self.assertIn("pipeline/SCHEMA.md", brief)
        self.assertNotIn("MAPPING_PLAYBOOK", brief)   # the brief stands alone: agents don't read the playbook
        self.assertIn(f"{self.map}/work/one/", brief)  # agents run at once: each keeps its scratch files apart
        help_ = tool("brief.py", "--help")
        self.assertEqual(help_.returncode, 0)
        self.assertIn('"areas"', help_.stdout)

    def test_brief_gives_a_route_declared_in_two_areas_to_one(self):
        # a root router declares a route and forwards it to a handler in another area (Miniflux's
        # POST /accounts/ClientLogin): both agents boxed it, and the merge failed on a duplicate id
        routes = os.path.join(self.t, "routes.json")
        Path(routes).write_text(json.dumps([["POST", "/login", "src/a.py:3"], ["GET", "/a", "src/a.py:5"],
                                            ["POST", "/login", "src/b.py:1"], ["GET", "/b", "src/b.py:1"]]),
                                encoding="utf-8")
        areas = {"map": self.map, "checkout": self.repo.root, "out": os.path.join(self.t, "briefs"),
                 "slices": os.path.join(self.t, "slices"), "routes": {"web": routes}, "areas": {
                     "root": {"app": "src/", "service": "web", "own": ["src/a.py"]},
                     "api": {"app": "src/", "service": "web", "own": ["src/b.py"]}}}
        path = os.path.join(self.t, "areas.json")
        Path(path).write_text(json.dumps(areas), encoding="utf-8")
        r = tool("brief.py", path)
        self.assertIn("ROUTE IN TWO AREAS POST /login: root boxes it, api references it (src/b.py:1)", r.stdout)
        root = Path(self.t, "briefs", "root.md").read_text(encoding="utf-8")
        api = Path(self.t, "briefs", "api.md").read_text(encoding="utf-8")
        self.assertIn("## Routes in your files (2)\n  POST /login   src/a.py:3", root)
        self.assertIn("## Routes in your files (1)\n  GET /b   src/b.py:1", api)
        self.assertIn("boxed by another area: reference these ids, don't box them again\n  POST /login   (area root)", api)
        self.assertNotIn("boxed by another area", root)
        # findings go to a file as they are found, so a long run that loses its early context keeps them
        self.assertIn(f"{self.map}/work/api/findings.md", api)



class DepthCheck(unittest.TestCase):
    """depthcheck.py: the public definitions a map is expected to box, in each language it reads."""

    def test_php_public_definitions(self):
        sys.path.insert(0, PIPE)
        import depthcheck
        with tempfile.TemporaryDirectory() as t:
            files = {
                "src/Cart.php": "<?php\nnamespace Shop;\nfinal class Cart {\n"
                                "    public function total() {}\n"
                                "    function clear() {}\n"
                                "    public static function make() {}\n"
                                "    private function secret() {}\n"
                                "    protected function internal() {}\n"
                                "    public function __construct() {}\n"
                                "}\nfunction checkout() {}\n",
                "src/Types.php": "<?php\ninterface Store {\n    function load();\n}\n"
                                 "trait Shared {\n    public function save() {}\n}\n"
                                 "enum State: string {\n    case Ready = 'ready';\n"
                                 "    public function label() {}\n}\n",
                "tests/Example.php": "<?php\nfunction fake() {}\n",
            }
            for name, content in files.items():
                path = Path(t, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            defs = depthcheck.public_defs(t)
            self.assertEqual(defs, {
                "src/Cart.php": ["Cart", "Cart.total", "Cart.clear", "Cart.make", "checkout"],
                "src/Types.php": ["Store", "Store.load", "Shared", "Shared.save", "State", "State.label"],
            })
            have = depthcheck.boxed(["f:src/Cart.php#Cart.total"])
            self.assertTrue(depthcheck.has_box("Cart.total", have["src/Cart.php"]))
            self.assertFalse(depthcheck.has_box("Cart.clear", have["src/Cart.php"]))

    def test_public_definitions_by_language(self):
        sys.path.insert(0, PIPE)
        import depthcheck
        with tempfile.TemporaryDirectory() as t:
            files = {
                "pkg/core.py": "import os\nclass Engine:\n    def run(self): ...\ndef start(): ...\ndef _private(): ...\n",
                "pkg/test_core.py": "def test_start(): ...\n",
                "web/api.ts": "export async function fetchOrders() {}\nexport class Cart {}\nconst hidden = 1\nexport default function App() {}\n",
                "svc/main.go": "package main\nfunc Serve() {}\nfunc helper() {}\ntype Order struct{}\nfunc (o *Order) Total() int { return 0 }\n",
                "lib/src/lib.rs": "pub fn parse() {}\nfn inner() {}\npub struct Token;\n",
                "tests/test_e2e.py": "def check(): ...\n",
                "docs/conf.py": "def setup(app): ...\n",
                "node_modules/x/index.js": "export function vendored() {}\n",
                "web/types.generated.ts": "export const generatedThing = 1\n",
                "web/generated/graphql.ts": "export function gql() {}\n",
                "web/schema.ts": "// Code generated by a tool. DO NOT EDIT.\nexport function made() {}\n",
                "Input/GameInput.cs": "// GENERATED AUTOMATICALLY FROM 'Assets/Settings/Input/GameInput.inputactions'\n\n"
                                      "public class GameInput { public void Enable() { } }\n",   # Unity's Input System
                "web/model.ts": "export type Order = {id: string}\nexport interface Line {}\nexport function total() {}\n",
                "README.md": "# not code\n",
                # the public methods of exported classes: not constructors, private ones or what a comment
                # or a string says
                "web/basket.ts": "export class Basket<T = Item> extends Base implements Shop {\n"
                                 "  private items: Item[] = [];\n  static create(): Basket { return new Basket(); }\n"
                                 "  constructor(private api: Api) { super(); }\n"
                                 "  async add(item: Item): Promise<void> { if (item) { this.items.push(item); } }\n"
                                 "  get size() { return this.items.length; }\n  private recount() {}\n"
                                 "  protected hook() {}\n  #secret() {}\n  onClick = () => { this.add(x) };\n"
                                 "  // remove(item) {}\n  label = \"fake(\";\n}\nclass Hidden { visible() {} }\n",
                "src/shop/Order.java": "package shop;\n@Entity\npublic class Order extends Base\n"
                                       "        implements Serializable {\n"
                                       "    private final List<Line> lines = new ArrayList<>();\n"
                                       "    public Order(String id) { this.id = id; }\n"
                                       "    public BigDecimal total() { return sum(l -> { return l.price(); }); }\n"
                                       "    @Override\n    public String toString() { return \"Order(\" + id + \")\"; }\n"
                                       "    public static <T> List<T> copy(List<T> xs) { return xs; }\n"
                                       "    void packagePrivate() {}\n    private void recalc() {}\n}\n",
                "src/shop/Repo.java": "package shop;\npublic interface Repo { Order find(String id); private void helper() {} }\n",
                "app/Cart.kt": "package app\n\ndata class Line(val sku: String, val qty: Int = 1)\nclass Cart(\n"
                               "    private val repo: Repo,\n) : Base(), Shop {\n    fun add(line: Line) { lines += line }\n"
                               "    override suspend fun checkout(): Receipt = repo.save(this)\n"
                               "    private fun recount() {}\n    internal fun audit() {}\n"
                               "    companion object { fun empty() = Cart(Repo()) }\n}\n"
                               "private class Secret { fun leak() {} }\nfun topLevel() {}\n",
                "app/src/jvmTest/CartCheck.kt": "class CartCheck { fun adds() {} }\n",   # a test source set
                "Shop/Checkout.cs": "namespace Shop\n{\n    [Serializable]\n    public sealed class Checkout : IDisposable\n    {\n"
                                    "        public Checkout(Cart cart) { _cart = cart; }\n"
                                    "        public decimal Total => _cart.Sum();\n"
                                    "        public async Task<Receipt> PayAsync(Card card) { if (card == null) { throw new E(); } }\n"
                                    "        public static T Parse<T>(string s) where T : new() { return new T(); }\n"
                                    "        void IDisposable.Dispose() { }\n        internal void Audit() { }\n"
                                    "        private void Log(string m) { }\n    }\n"
                                    "    public interface IGateway { Task<Receipt> Charge(Card card); }\n"
                                    "    internal class Hidden { public void Visible() { } }\n}\n",
            }
            for rel, text in files.items():
                Path(t, rel).parent.mkdir(parents=True, exist_ok=True)
                Path(t, rel).write_text(text, encoding="utf-8")
            self.assertEqual(depthcheck.public_defs(t), {
                "pkg/core.py": ["Engine", "Engine.run", "start"],
                "web/api.ts": ["fetchOrders", "Cart", "App"],
                "svc/main.go": ["Serve", "Order", "Order.Total"],
                "lib/src/lib.rs": ["parse", "Token"],
                "web/model.ts": ["total"],   # generated files and TypeScript types don't count
                "web/basket.ts": ["Basket", "Basket.create", "Basket.add", "Basket.size", "Basket.onClick"],
                "src/shop/Order.java": ["Order", "Order.total", "Order.toString", "Order.copy"],
                "src/shop/Repo.java": ["Repo", "Repo.find"],   # an interface's methods are public
                "app/Cart.kt": ["Line", "Cart", "Cart.add", "Cart.checkout", "topLevel"],
                "Shop/Checkout.cs": ["Checkout", "Checkout.PayAsync", "Checkout.Parse", "IGateway", "IGateway.Charge"]})
            have = depthcheck.boxed(["f:pkg/core.py#Engine.run", "f:web/api.ts#Cart", "f:pkg/core.py", "f:svc/main.go#Total"])
            self.assertEqual(have, {"pkg/core.py": {"Engine", "Engine.run"}, "web/api.ts": {"Cart"},
                                    "svc/main.go": {"Total"}})
            self.assertTrue(depthcheck.has_box("Engine.run", have["pkg/core.py"]))
            self.assertTrue(depthcheck.has_box("Order.Total", have["svc/main.go"]))   # the class left out of the id
            self.assertFalse(depthcheck.has_box("start", have["pkg/core.py"]))
            # a file that defines one or two public names is mapped at symbol level by its own file box
            Path(t, "map").mkdir()
            Path(t, "map", "topo-data.json").write_text(json.dumps({"nodes": [
                {"id": "f:web/model.ts"}, {"id": "f:pkg/core.py"}], "edges": []}), encoding="utf-8")
            c = depthcheck.check(os.path.join(t, "map"), t, "standard")
            self.assertNotIn("web/model.ts", c["missing"])        # one public name: its file box counts
            self.assertIn("pkg/core.py", c["missing"])            # three: they need boxes of their own
            self.assertEqual(c["per_area"][0][1], 1)
            # and so it is held to the connection floor like the symbol boxes it stands in for
            self.assertEqual((c["per_area"][0][4], c["standins"], c["measured"], c["lone"]), (1, 1, 1, ["f:web/model.ts"]))
            Path(t, "map", "topo-data.json").write_text(json.dumps({"nodes": [
                {"id": "f:web/model.ts"}, {"id": "f:pkg/core.py"}, {"id": "f:pkg/core.py#start"}],
                "edges": [{"from": "f:web/model.ts", "to": "f:pkg/core.py#start", "kind": "calls"}]}), encoding="utf-8")
            c = depthcheck.check(os.path.join(t, "map"), t, "standard")
            self.assertEqual((c["per_area"][0][1], c["per_area"][0][4], c["measured"], c["lone"]), (2, 1, 2, []))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                depthcheck.report(os.path.join(t, "map"), t)
            self.assertIn("1 symbol boxes and 1 file box of files with one or two public names", out.getvalue())
            self.assertIn("symbol boxes and the file boxes standing in for them with a connection: 2/2", out.getvalue())
            # an area's symbol boxes: 65% of its public definitions, counting at most 75
            self.assertEqual((depthcheck.symbols_needed(54), depthcheck.symbols_needed(623)), (36, 49))
            # the three depths: an overview needs no symbol boxes, deep counts every public definition
            self.assertEqual([depthcheck.symbols_needed(623, lv) for lv in ("overview", "standard", "deep")], [0, 49, 405])
            self.assertEqual([depthcheck.full_depth(623, 3, lv) for lv in ("overview", "standard", "deep")],
                             [False, False, True])
            self.assertTrue(depthcheck.full_depth(54, 1, "standard"))

    def test_a_unity_project(self):
        sys.path.insert(0, PIPE)
        import depthcheck
        import init
        with tempfile.TemporaryDirectory() as t:
            files = {
                # the engine calls Update and OnTriggerEnter2D by name; Reset here is the game's own method
                "Assets/Scripts/Coin.cs": "using UnityEngine;\nnamespace Game {\n    public class Coin : MonoBehaviour {\n"
                                          "        public void Update() {}\n        public virtual void OnTriggerEnter2D(Collider2D c) {}\n"
                                          "        public void Collect() {}\n        public void Reset() {}\n    }\n}\n",
                # outside a Unity script those names are ordinary methods
                "Server/Clock.cs": "namespace Server {\n    public class Clock {\n        public void Update() {}\n        public void Tick() {}\n    }\n}\n",
                # Unity's vendored folders sit directly under Assets/; a Plugins folder elsewhere is the project's own
                "Assets/Standard Assets/Input/Joystick.cs": "using UnityEngine;\npublic class Joystick : MonoBehaviour {\n    public void Move() {}\n}\n",
                "Assets/Plugins/Save/SaveGame.cs": "public static class SaveGame {\n    public static void Save() {}\n}\n",
                "Server/Plugins/Mailer.cs": "public class Mailer {\n    public void Send() {}\n}\n",
            }
            for p, body in files.items():
                Path(t, p).parent.mkdir(parents=True, exist_ok=True)
                Path(t, p).write_text(body, encoding="utf-8")
            defs = depthcheck.public_defs(t)
            self.assertEqual(defs["Assets/Scripts/Coin.cs"], ["Coin", "Coin.Collect", "Coin.Reset"])
            self.assertEqual(defs["Server/Clock.cs"], ["Clock", "Clock.Update", "Clock.Tick"])
            self.assertEqual(sorted(defs), ["Assets/Scripts/Coin.cs", "Server/Clock.cs", "Server/Plugins/Mailer.cs"])
            self.assertEqual(depthcheck.code_file_count(t), 3)
            self.assertEqual(init.survey(t)["code"], 3)     # ORIENT.md sizes the map the same way

    def test_a_map_names_its_own_vendored_folders(self):
        sys.path.insert(0, PIPE)
        import depthcheck
        with tempfile.TemporaryDirectory() as t:
            co, m = os.path.join(t, "checkout"), os.path.join(t, "map")
            files = {"Assets/Scripts/Coin.cs": "public class Coin {\n    public void Collect() {}\n    public void Spin() {}\n}\n",
                     # a tween library the project copied into a folder of its own naming
                     "Assets/Addons/Tween/Tweener.cs": "public static class Tweener {\n    public static void Fade() {}\n    public static void Move() {}\n}\n",
                     "Assets/AddonsGuide.cs": "public class AddonsGuide {\n    public void Show() {}\n    public void Hide() {}\n}\n"}
            for p_, body in files.items():
                Path(co, p_).parent.mkdir(parents=True, exist_ok=True)
                Path(co, p_).write_text(body, encoding="utf-8")
            Path(m).mkdir()
            Path(m, "topo-data.json").write_text(json.dumps({"nodes": [{"id": "f:Assets/Scripts/Coin.cs#Coin"}], "edges": []}), encoding="utf-8")
            Path(m, "topo.config.json").write_text(json.dumps({"vendored": ["Assets/Addons/"]}), encoding="utf-8")
            self.assertEqual(depthcheck.map_vendored(m), ("Assets/Addons/",))
            self.assertEqual(sorted(depthcheck.public_defs(co, depthcheck.map_vendored(m))), ["Assets/AddonsGuide.cs", "Assets/Scripts/Coin.cs"])
            self.assertEqual((depthcheck.code_file_count(co), depthcheck.code_file_count(co, ("Assets/Addons/",))), (3, 2))
            c = depthcheck.check(m, co, "standard")
            self.assertEqual((c["total"], c["vendored"]), (6, (("Assets/Addons/",), 3)))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                depthcheck.report(m, co)
            self.assertIn("left out: 3 in the 1 vendored prefix topo.config.json names (Assets/Addons/)", out.getvalue())
            self.assertNotIn("Tweener", out.getvalue())
            # a brief doesn't ask its agent to box them
            Path(m, "areas.json").write_text(json.dumps({"map": m, "checkout": co, "out": os.path.join(t, "briefs"),
                "slices": os.path.join(t, "slices"), "areas": {"game": {"app": "", "parents": ["g.game"], "prefixes": ["g"],
                "budget": 50, "own": ["Assets/"]}}}), encoding="utf-8")
            subprocess.run([sys.executable, "-I", os.path.join(PIPE, "brief.py"), os.path.join(m, "areas.json")],
                           check=True, capture_output=True)
            text = Path(t, "briefs", "game.md").read_text(encoding="utf-8")
            self.assertIn("Coin.Collect", text)
            self.assertNotIn("Tweener.Fade", text)
            # anything but a list of path prefixes is refused
            Path(m, "topo.config.json").write_text(json.dumps({"vendored": "Assets/Addons/"}), encoding="utf-8")
            with self.assertRaises(SystemExit):
                depthcheck.map_vendored(m)

    def test_more_areas_finish_sooner_not_deeper(self):
        sys.path.insert(0, PIPE)
        import depthcheck
        # the floors are set for the areas the depth suggests, never for more
        self.assertEqual([depthcheck.floor_areas(n, 3) for n in (1, 3, 18)], [1, 3, 3])
        # standard on 623 definitions in 3 areas: 49 symbol boxes each, about 147 in all; in 18 areas the
        # cap of 75 is divided by 6, so each needs 9 and the map about the same in all
        self.assertEqual(depthcheck.symbols_needed(350, "standard", 3 / 18), 9)
        self.assertEqual(depthcheck.symbols_needed(30, "standard", 3 / 18), 9)
        self.assertEqual(depthcheck.symbols_needed(5, "standard", 3 / 18), 4)
        self.assertEqual(depthcheck.symbols_needed(350, "deep", 7 / 18), 228)   # deep has no cap to divide
        # excerpts are divided the same way, at least 2 an area; an overview's 3 an area stay at least 2
        self.assertEqual([depthcheck.excerpts_per_area("standard", s) for s in (1, 3 / 18)], [10, 2])
        self.assertEqual(depthcheck.excerpts_per_area("overview", 1 / 5), 2)
        # whether every definition fits is decided by the suggested areas: 18 areas don't make standard deep
        self.assertFalse(depthcheck.full_depth(623, depthcheck.floor_areas(18, 3), "standard"))
        self.assertTrue(depthcheck.full_depth(623, 18, "standard"))

    def test_brief_flags_an_area_far_larger_than_the_rest(self):
        sys.path.insert(0, PIPE)
        import brief
        sizes = {"a": 1000, "b": 1200, "c": 900, "tests": 9000}
        self.assertEqual(brief.large_areas(sizes), {"tests": 9000})
        self.assertEqual(brief.large_areas({"a": 1000, "b": 9000}), {})   # fewer than four areas: no median to go by
        self.assertEqual(brief.large_areas({"a": 1000, "b": 1200, "c": 900, "d": 2500}), {})


class Depths(unittest.TestCase):
    """depths.py: the built-in depths, a machine's own under "depths", and a map's depth kept in full."""

    def setUp(self):
        sys.path.insert(0, PIPE)
        import depths
        self.depths = depths
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self.tmp.name, "config.json")
        self.old = os.environ.get("TOPO_CONFIG")
        os.environ["TOPO_CONFIG"] = self.cfg

    def tearDown(self):
        if self.old is None:
            os.environ.pop("TOPO_CONFIG", None)
        else:
            os.environ["TOPO_CONFIG"] = self.old
        self.tmp.cleanup()

    def config(self, data):
        Path(self.cfg).write_text(json.dumps(data), encoding="utf-8")

    def test_a_machine_adds_its_own_depth(self):
        d = self.depths
        self.assertEqual(list(d.levels()), ["overview", "standard", "deep"])
        self.config({"depths": {"review": {"symbols": 0.4, "excerpts": 6, "about": "the main functions only"}}})
        review = d.resolve("review")
        # what it doesn't say comes from standard
        self.assertEqual((review["symbols"], review["cap"], review["excerpts"], review["connect"]), (0.4, 75, 6, "symbols"))
        self.config({"depths": {"skim": {"based_on": "overview", "excerpts": 1}}})
        self.assertEqual((d.resolve("skim")["connect"], d.resolve("skim")["symbols"]), ("files", 0.0))
        # a map keeps a depth of its own in full, so another machine still knows its floors
        stored = d.stored(d.resolve("skim"))
        self.assertEqual((stored["name"], stored["excerpts"], stored["connect"]), ("skim", 1, "files"))
        self.assertEqual(d.resolve(stored), d.resolve("skim"))
        self.assertEqual(d.stored(d.resolve("deep")), "deep")
        shown = subprocess.run([sys.executable, "-I", os.path.join(PIPE, "depths.py"), "--show", "skim"],
                               capture_output=True, text=True, env=dict(os.environ, TOPO_CONFIG=self.cfg), encoding="utf-8")
        self.assertEqual(json.loads(shown.stdout), stored)
        import depthcheck
        self.assertEqual(depthcheck.symbols_needed(100, {**d.resolve("standard"), "symbols": 0.4}), 30)

    def test_a_depth_that_doesnt_make_sense_is_refused(self):
        d = self.depths
        for spec, words in (({"symbols": 2}, "share from 0 to 1"), ({"connect": "vibes"}, "symbols or files"),
                            ({"based_on": "bottomless"}, "is based on"), ({"precision": 0}, "unknown precision"),
                            ({"agents": ["dice"]}, "agents must be")):
            self.config({"depths": {"mine": spec}})
            with self.assertRaises(d.DepthError) as e:
                d.levels()
            self.assertIn(words, str(e.exception))
        self.config({"depths": {"deep": {"symbols": 0.1}}})
        with self.assertRaises(d.DepthError) as e:
            d.levels()
        self.assertIn("is built in", str(e.exception))


class Contracts(unittest.TestCase):
    """contracts.py on made-up repositories: a platform that serves routes, a shop that calls them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = self.tmp.name
        self.platform = Repo(os.path.join(self.t, "platform"))
        self.platform.write("api/main.py", "from fastapi import FastAPI\napp = FastAPI()\n"
                            "app.include_router(items.router, prefix='/v1')\n@app.get('/health')\ndef h(): ...\n")
        self.platform.write("api/items.py", "from fastapi import APIRouter\nrouter = APIRouter(prefix='/items')\n"
                            "@router.get('/{key}')\ndef get(key): ...\n")
        self.old = self.platform.commit("items can be read")
        self.platform.write("api/items.py", "from fastapi import APIRouter\nrouter = APIRouter(prefix='/items')\n"
                            "@router.get('/{key}')\ndef get(key): ...\n@router.post('/{key}/hold')\ndef hold(key): ...\n")
        self.platform.commit("items can be held")
        self.platform.write("README.md", "platform\n")
        self.head = self.platform.commit("docs")
        self.shop = Repo(os.path.join(self.t, "shop"))
        self.contracts = os.path.join(self.t, "contracts.json")

    def tearDown(self):
        self.tmp.cleanup()

    def write_shop(self):
        """A caller with one call of every kind contracts.py reads."""
        self.shop.write("shop/client.py", "\n".join([
            "import os, httpx",
            "PLATFORM = os.getenv('PLATFORM_URL', 'https://api.platform.example')",
            "class Client:",
            "    def __init__(self, base=None):",
            "        self.base = (base or PLATFORM).rstrip('/')",
            "    def hold(self, key):",
            "        return httpx.post(f'{self.base}/v1/items/{key}/hold', json={})",
            "    def hold_quoted(self, key):",
            "        return httpx.post(f\"{self.base}/v1/items/{quote(key, safe='')}/hold\", json={})",
            "    def order(self):",
            "        url = f'{self.base}/v1/orders'",
            "        return httpx.post(url)",
            "    def read(self, key):",
            "        return httpx.put(f'{PLATFORM}/v1/items/{key}')",
            "    def health(self):",
            "        with httpx.Client(base_url=PLATFORM) as c:",
            "            return c.get('/health')",
            "def elsewhere():",
            "    base = 'https://other.example'",
            "    return httpx.get(f'{base}/not/the/platform')",
            ""]))
        self.shop.write("web/api.ts", "const baseUrl = process.env.PLATFORM_URL;\n"
                        "export const item = (k: string) => fetch(`${baseUrl}/v1/items/${k}`);\n")
        self.shop.write("ops/smoke.sh", 'curl -sS -X POST \\\n  "${PLATFORM_URL}/v1/items/x/hold"\n'
                        'curl -sS "https://api.platform.example/v2/status"\n')
        self.shop.write("shop/test_client.py", "httpx.get(f'{PLATFORM}/v1/fake')\n")
        return self.shop.commit()

    def run_check(self, callers, target=None):
        target = target or {"repo": self.platform.root, "folder": "api"}
        Path(self.contracts).write_text(json.dumps({"contracts": [{"name": "Platform", "target": target, "callers": callers}]}), encoding="utf-8")
        out = os.path.join(self.t, "report.json")
        r = tool("contracts.py", self.contracts, "--out", out)
        report = json.loads(Path(out).read_text(encoding="utf-8")) if os.path.exists(out) else None
        return r, report

    def caller(self, **extra):
        return {"name": "Shop", "repo": self.shop.root, "bases": ["PLATFORM_URL"],
                "patterns": [r"https://api\.platform\.example"], **extra}

    def test_unserved_routes_and_methods_fail(self):
        self.write_shop()
        self.shop.write("shop/late.py", "import os\nhttpx.get(f\"{os.getenv('PLATFORM_URL')}/uncommitted\")\n")
        r, rep = self.run_check([self.caller()])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        calls = {(c["method"], c["path"]): c for c in rep["contracts"][0]["callers"][0]["calls"]}
        self.assertEqual(calls[("POST", "/v1/items/{key}/hold")]["target"], "served")
        self.assertEqual(calls[("POST", "/v1/items/{quote(key, safe='')}/hold")]["target"], "served")  # quotes in a placeholder
        self.assertEqual(calls[("POST", "/v1/items/x/hold")]["sites"], ["ops/smoke.sh:2"])   # curl -X POST
        self.assertEqual(calls[("POST", "/v1/orders")]["target"], "missing")                   # url = ...; post(url)
        self.assertEqual(calls[("PUT", "/v1/items/{key}")]["target"], "method")                # served as GET only
        self.assertEqual(calls[("GET", "/health")]["target"], "served")                        # client with base_url
        self.assertEqual(calls[("GET", "/v1/items/${k}")]["target"], "served")                 # fetch, template literal
        self.assertEqual(calls[("GET", "/v2/status")]["target"], "missing")                    # a literal URL
        paths = {p for _, p in calls}
        self.assertNotIn("/not/the/platform", paths)   # another service's base
        self.assertNotIn("/v1/fake", paths)            # tests are skipped
        self.assertNotIn("/uncommitted", paths)        # only committed files are read
        self.assertIn("not served at", r.stdout)

    def test_a_route_served_for_any_method_matches_every_method(self):
        sys.path.insert(0, PIPE)
        import contracts
        served = contracts.Served([("ANY", "/polls/{pk}/", "web/polls/views.py:4"),
                                   ("GET", "/items/{id}", "api/items.py:3")], "test")
        self.assertEqual(served.check("POST", "/polls/7/")[0], "served")
        self.assertEqual(served.check("DELETE", "/items/7")[0], "method")

    def test_all_served_passes(self):
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.post(f'{B}/v1/items/a/hold')\n")
        self.shop.commit()
        r, rep = self.run_check([{"name": "Shop", "repo": self.shop.root, "bases": ["PLATFORM_URL"]}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("all contracts hold", r.stdout)

    def test_a_next_optional_catch_all_serves_its_bare_path(self):
        self.platform.write("web/app/api/[[...route]]/route.ts", "export const GET = read;")
        self.platform.write("web/app/docs/[...page]/route.ts", "export const GET = read;")
        self.platform.commit("a Next.js app")
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.get(f'{B}/api')\n"
                        "httpx.get(f'{B}/api/items/7')\nhttpx.get(f'{B}/docs')\nhttpx.get(f'{B}/docs/intro')\n")
        self.shop.commit()
        r, rep = self.run_check([self.caller()], {"repo": self.platform.root, "folder": "web"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual({c["path"]: c["target"] for c in rep["contracts"][0]["callers"][0]["calls"]}, {
            "/api": "served", "/api/items/7": "served",
            "/docs": "missing", "/docs/intro": "served"})   # [...page] needs at least one segment

    def test_submodule_pin_is_checked_at_its_commit(self):
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.post(f'{B}/v1/items/a/hold')\n")
        sh(self.shop.root, "git", "add", "-A")
        sh(self.shop.root, "git", "update-index", "--add", "--cacheinfo", f"160000,{self.old},vendor/platform")
        sh(self.shop.root, "git", "commit", "-q", "-m", "pin the platform")
        r, rep = self.run_check([{"name": "Shop", "repo": self.shop.root, "bases": ["PLATFORM_URL"],
                                  "pin": {"path": "vendor/platform", "max_behind": 1}}])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        caller = rep["contracts"][0]["callers"][0]
        self.assertEqual(caller["pin"]["kind"], "submodule")
        self.assertEqual(caller["pin"]["behind"], 2)
        self.assertEqual(caller["calls"][0]["target"], "served")
        self.assertEqual(caller["calls"][0]["pin"], "missing")   # the hold route came after the pin
        self.assertIn("2 commit(s) behind", r.stdout)
        self.assertIn("more than the 1 allowed", r.stdout)

    def test_vendored_copy_pin(self):
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.get(f'{B}/v1/items/a')\n")
        for f in ("api/main.py", "api/items.py"):
            self.shop.write("vendor/platform/" + f, sh(self.platform.root, "git", "show", f"{self.old}:{f}"))
        self.shop.write("vendor/platform/VENDORED", f"platform from the platform repository, commit {self.old[:7]}, vendored 2026-01-01\n")
        self.shop.write("vendor/platform/api/self_call.py", "httpx.get(f'{PLATFORM_URL}/its/own/route')\n")
        self.shop.commit()
        r, rep = self.run_check([{"name": "Shop", "repo": self.shop.root, "bases": ["PLATFORM_URL"],
                                  "pin": {"path": "vendor/platform"}}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        caller = rep["contracts"][0]["callers"][0]
        self.assertEqual((caller["pin"]["kind"], caller["pin"]["behind"]), ("vendored", 2))
        self.assertEqual([(c["path"], c["pin"]) for c in caller["calls"]], [("/v1/items/a", "served")])  # the copy is not a caller

    def test_openapi_target(self):
        self.platform.write("openapi.json", json.dumps({"paths": {"/v1/items/{id}": {"get": {}}}}))
        self.platform.commit("schema")
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.get(f'{B}/v1/items/a')\n"
                        "httpx.post(f'{B}/v1/items/a')\n")
        self.shop.commit()
        r, rep = self.run_check([{"name": "Shop", "repo": self.shop.root, "bases": ["PLATFORM_URL"]}],
                                target={"repo": self.platform.root, "openapi": "openapi.json"})
        statuses = {c["method"]: c["target"] for c in rep["contracts"][0]["callers"][0]["calls"]}
        self.assertEqual(statuses, {"GET": "served", "POST": "method"})
        self.assertEqual(r.returncode, 1)

    def test_known_failures_are_reported_but_pass_until_fixed(self):
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.get(f'{B}/v1/gone')\n")
        self.shop.commit()
        caller = {"name": "Shop", "repo": self.shop.root, "bases": ["PLATFORM_URL"],
                  "known": [{"route": "GET /v1/gone", "why": "reported to the platform team"}]}
        r, rep = self.run_check([caller])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("✗ known GET", r.stdout)
        self.assertIn("1 known failure", r.stdout)
        self.assertEqual(tool("contracts.py", self.contracts, "--strict").returncode, 1)
        self.shop.write("shop/client.py", "import os, httpx\nB = os.environ['PLATFORM_URL']\nhttpx.get(f'{B}/health')\n")
        self.shop.commit("fixed")
        r, _ = self.run_check([caller])
        self.assertEqual(r.returncode, 1)
        self.assertIn("no longer fails", r.stdout)

    def test_repositories_are_left_untouched(self):
        self.write_shop()
        before = [sh(repo.root, "git", "status", "--porcelain", "--ignored") + sh(repo.root, "git", "for-each-ref")
                  for repo in (self.platform, self.shop)]
        self.run_check([self.caller()])
        after = [sh(repo.root, "git", "status", "--porcelain", "--ignored") + sh(repo.root, "git", "for-each-ref")
                 for repo in (self.platform, self.shop)]
        self.assertEqual(before, after)

    def test_repositories_read_through_the_drift_watch_mirrors(self):
        self.write_shop()
        _, direct = self.run_check([self.caller()])
        private = os.path.join(self.t, "private")
        os.makedirs(os.path.join(private, "acme-map"))
        gone = {"app:platform": os.path.join(self.t, "gone", "platform"), "app:shop": os.path.join(self.t, "gone", "shop")}
        mirrors = {key: os.path.join(private, "mirrors", key[4:] + ".git") for key in gone}
        for key, repo in (("app:platform", self.platform), ("app:shop", self.shop)):
            sh(self.t, "git", "clone", "-q", "--mirror", repo.root, mirrors[key])
        Path(private, "acme-map", "clones.json").write_text(json.dumps(gone), encoding="utf-8")          # clones this machine lacks
        Path(private, "mirrors", "acme-map.clones.json").write_text(json.dumps(mirrors), encoding="utf-8")
        Path(self.contracts).write_text(json.dumps({"contracts": [{"name": "Platform",
            "target": {"repo": gone["app:platform"], "folder": "api"}, "callers": [{**self.caller(), "repo": gone["app:shop"]}]}]}), encoding="utf-8")
        self.assertEqual(tool("contracts.py", self.contracts).returncode, 2)
        out = os.path.join(self.t, "mirrored.json")
        r = tool("contracts.py", self.contracts, "--mirrors", private, "--out", out)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(mirrors["app:platform"], r.stdout)
        calls = lambda rep: rep["contracts"][0]["callers"][0]["calls"]
        self.assertEqual(calls(json.loads(Path(out).read_text(encoding="utf-8"))), calls(direct))   # the same checks as from the clones

    def test_an_aspnet_server_with_its_base_class_in_another_project(self):
        self.platform.write("Shared/Base.cs", '[Route("api/[controller]")]\npublic abstract class Base : Controller { }\n')
        self.platform.write("Web/Users.cs", '''public class UsersController : Base
{
    [HttpGet("{id:int}")]
    public IActionResult Get(int id) => Ok();
    [HttpPost("Search")]
    public IActionResult Search() => Ok();
}
''')
        self.platform.commit("an ASP.NET server")
        self.shop.write("web/api.ts", "\n".join([
            "export const one = (id) => fetch(`${PLATFORM_URL}/api/Users/${id}`);",
            "export const find = () => fetch(`${PLATFORM_URL}/api/users/search?q=:)`, {",
            "  headers: { note: `(` }, body: JSON.stringify({ close: ')' }), method: 'POST' });",
            "export const gone = () => fetch(`${PLATFORM_URL}/api/Users/1/avatar`);",
            "export const last = () => fetch(`${PLATFORM_URL}/api/users/2`, { method: 'DELETE' });", ""]))
        self.shop.commit()
        for folder in ("Web", "Web/"):
            r, rep = self.run_check([self.caller()], {"repo": self.platform.root, "folder": folder})
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual({(c["method"], c["path"]): c["target"] for c in rep["contracts"][0]["callers"][0]["calls"]}, {
                ("GET", "/api/Users/${id}"): "served",
                ("POST", "/api/users/search"): "served",
                ("GET", "/api/Users/1/avatar"): "missing",
                ("DELETE", "/api/users/2"): "method",
            })
        # other servers tell upper and lower case apart
        sys.path.insert(0, PIPE)
        import contracts
        self.assertEqual(contracts.Served([("GET", "/items", "api/items.py:4")], "HEAD").check("GET", "/Items")[0], "missing")

    def test_a_caller_without_bases_is_a_bad_contract(self):
        self.write_shop()
        r, _ = self.run_check([{"name": "Shop", "repo": self.shop.root}])
        self.assertEqual(r.returncode, 2)
        self.assertIn("bases", r.stderr)


class UnityScenes(unittest.TestCase):
    """unity.py: which scripts each scene, prefab and ScriptableObject asset holds, from text and binary files."""
    COIN, PLAYER, SETTINGS, COIN_PREFAB = "1" * 32, "2" * 31 + "a", "3" * 32, "4" * 32

    def test_text_and_binary_files(self):
        sys.path.insert(0, PIPE)
        import brief
        import unity
        meta = lambda g: f"fileFormatVersion: 2\nguid: {g}\nMonoImporter:\n"
        script = lambda g: "--- !u!114 &50\nMonoBehaviour:\n  m_GameObject: {fileID: 0}\n  m_Script: {fileID: 11500000, guid: " + g + ", type: 3}\n"
        with tempfile.TemporaryDirectory() as t:
            files = {
                "game/ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 6000.0.1f1\n",
                "game/Assets/Scripts/Coin.cs": "public class Coin {}\n", "game/Assets/Scripts/Coin.cs.meta": meta(self.COIN),
                "game/Assets/Scripts/Player.cs": "public class Player {}\n", "game/Assets/Scripts/Player.cs.meta": meta(self.PLAYER),
                "game/Assets/Scripts/Settings.cs": "public class Settings {}\n", "game/Assets/Scripts/Settings.cs.meta": meta(self.SETTINGS),
                "game/Assets/Prefabs/Coin.prefab.meta": meta(self.COIN_PREFAB),
                "game/Assets/Prefabs/Coin.prefab": "%YAML 1.1\n--- !u!1 &10\nGameObject:\n  m_Name: Coin\n"
                    "--- !u!114 &11\nMonoBehaviour:\n  m_GameObject: {fileID: 10}\n  m_Script: {fileID: 11500000, guid: " + self.COIN + ", type: 3}\n",
                # a text scene: a GameObject holding Player, and the coin prefab placed twice
                "game/Assets/Scenes/Main.unity": "%YAML 1.1\n--- !u!1 &20\nGameObject:\n  m_Name: Hero\n"
                    "--- !u!114 &21\nMonoBehaviour:\n  m_GameObject: {fileID: 20}\n  m_Script: {fileID: 11500000, guid: " + self.PLAYER + ", type: 3}\n"
                    "--- !u!1001 &30\nPrefabInstance:\n  m_SourcePrefab: {fileID: 100100000, guid: " + self.COIN_PREFAB + ", type: 3}\n"
                    "--- !u!1001 &31\nPrefabInstance:\n  m_SourcePrefab: {fileID: 100100000, guid: " + self.COIN_PREFAB + ", type: 3}\n",
                # a ScriptableObject asset: a MonoBehaviour with no GameObject
                "game/Assets/Settings.asset": "%YAML 1.1\n" + script(self.SETTINGS),
                "game/Assets/Scripts/Unused.cs.meta": meta("5" * 32),
            }
            for p_, body in files.items():
                Path(t, p_).parent.mkdir(parents=True, exist_ok=True)
                Path(t, p_).write_text(body, encoding="utf-8")
            # a binary-serialized scene stores GUIDs as bytes, the two hex digits of each byte swapped
            Path(t, "game/Assets/Scenes/Level.unity").write_bytes(
                b"\0\0\0\x16" + unity.swapped(self.PLAYER) + b"\0" * 8 + unity.swapped(self.COIN_PREFAB) + b"\0" * 4)
            self.assertEqual(unity.projects(t), ["game/"])
            assets = unity.read(t, "game/")["assets"]
            main = assets["game/Assets/Scenes/Main.unity"]
            self.assertEqual((main["format"], main["scripts"], main["prefabs"], main["objects"]),
                             ("text", ["game/Assets/Scripts/Player.cs"], ["game/Assets/Prefabs/Coin.prefab"],
                              {"game/Assets/Scripts/Player.cs": ["Hero"]}))
            level = assets["game/Assets/Scenes/Level.unity"]
            self.assertEqual((level["format"], level["scripts"], level["prefabs"]),
                             ("binary", ["game/Assets/Scripts/Player.cs"], ["game/Assets/Prefabs/Coin.prefab"]))
            self.assertEqual(assets["game/Assets/Settings.asset"]["scripts"], ["game/Assets/Scripts/Settings.cs"])
            self.assertEqual(assets["game/Assets/Prefabs/Coin.prefab"]["objects"], {"game/Assets/Scripts/Coin.cs": ["Coin"]})
            text = unity.markdown(t)
            for line in ("# Unity project `game/` (Unity 6000.0.1f1)", "1 of these files are binary-serialized",
                         "- `Assets/Scenes/Main.unity`: `Assets/Scripts/Player.cs` on Hero. Places `Assets/Prefabs/Coin.prefab`",
                         "- `Assets/Scenes/Level.unity` (binary): `Assets/Scripts/Player.cs`. Refers to `Assets/Prefabs/Coin.prefab`",
                         "## ScriptableObject assets (1)"):
                self.assertIn(line, text)
            self.assertNotIn("Unused", text)
            # a brief gets only the files its area owns, and nothing outside a Unity project
            part = brief.unity_part({"checkout": t}, {"game/Assets/Scenes/Main.unity"})
            self.assertIn("### Scenes (1)", part)
            self.assertNotIn("Level.unity", part)
            self.assertEqual(brief.unity_part({"checkout": t}, {"game/Assets/Scripts/Coin.cs"}), "")

    def test_many_assets_of_one_script_share_a_line(self):
        sys.path.insert(0, PIPE)
        import unity
        meta = lambda g: f"fileFormatVersion: 2\nguid: {g}\nMonoImporter:\n"
        holds = lambda g: "%YAML 1.1\n--- !u!114 &50\nMonoBehaviour:\n  m_GameObject: {fileID: 0}\n  m_Script: {fileID: 11500000, guid: " + g + ", type: 3}\n"
        with tempfile.TemporaryDirectory() as t:
            files = {"ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 2022.3.1f1\n",
                     "Assets/Scripts/Settings.cs.meta": meta(self.SETTINGS), "Assets/Scripts/Coin.cs.meta": meta(self.COIN),
                     "Assets/Data/Easy.asset": holds(self.SETTINGS), "Assets/Data/Hard.asset": holds(self.SETTINGS),
                     "Assets/Data/Old/Legacy.asset": holds(self.SETTINGS), "Assets/Data/Odd.asset": holds(self.COIN),
                     "Assets/Rocks/RockA.prefab": holds(self.COIN), "Assets/Rocks/RockB.prefab": holds(self.COIN),
                     "Assets/Rocks/RockC.prefab": holds(self.COIN), "Assets/Big/Boulder.prefab": holds(self.COIN)}
            for p_, body in files.items():
                Path(t, p_).parent.mkdir(parents=True, exist_ok=True)
                Path(t, p_).write_text(body, encoding="utf-8")
            text = unity.markdown(t)
            # three assets of one script share a line naming their common folder; one of another script keeps its own
            self.assertIn("- 3 assets in 2 folders under `Assets/Data/` (Easy, Hard, Legacy): `Assets/Scripts/Settings.cs`", text)
            self.assertIn("- `Assets/Data/Odd.asset`: `Assets/Scripts/Coin.cs`", text)
            # three prefabs in one folder holding the same scripts share a line; one in another folder keeps its own
            self.assertIn("- 3 prefabs in `Assets/Rocks/` (RockA, RockB, RockC): `Assets/Scripts/Coin.cs`", text)
            self.assertIn("- `Assets/Big/Boulder.prefab`: `Assets/Scripts/Coin.cs`", text)

    def test_a_scene_names_its_prefabs_by_folder_and_counts_scenery(self):
        sys.path.insert(0, PIPE)
        import unity
        meta = lambda g: f"fileFormatVersion: 2\nguid: {g}\nMonoImporter:\n"
        place = lambda *gs: "".join(f"--- !u!1001 &{60 + i}\nPrefabInstance:\n  m_SourcePrefab: {{fileID: 100100000, guid: {g}, type: 3}}\n"
                                    for i, g in enumerate(gs))
        holds = "--- !u!114 &50\nMonoBehaviour:\n  m_GameObject: {fileID: 0}\n  m_Script: {fileID: 11500000, guid: " + self.COIN + ", type: 3}\n"
        gate1, gate2, rock1, rock2, hut = ("a" * 32, "b" * 32, "c" * 32, "d" * 32, "e" * 32)
        with tempfile.TemporaryDirectory() as t:
            files = {"ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 2022.3.1f1\n",
                     "Assets/Scripts/Coin.cs.meta": meta(self.COIN),
                     "Assets/Gates/Gate1.prefab": "%YAML 1.1\n" + holds, "Assets/Gates/Gate1.prefab.meta": meta(gate1),
                     "Assets/Gates/Gate2.prefab": "%YAML 1.1\n" + holds, "Assets/Gates/Gate2.prefab.meta": meta(gate2),
                     # rocks hold no script; a hut holds none either, but places a gate, which does
                     "Assets/Nature/Rock1.prefab": "%YAML 1.1\n", "Assets/Nature/Rock1.prefab.meta": meta(rock1),
                     "Assets/Nature/Rock2.prefab": "%YAML 1.1\n" + place(rock1), "Assets/Nature/Rock2.prefab.meta": meta(rock2),
                     "Assets/Hut.prefab": "%YAML 1.1\n" + place(gate1), "Assets/Hut.prefab.meta": meta(hut),
                     "Assets/Scenes/Town.unity": "%YAML 1.1\n" + place(gate1, gate2, rock1, rock2, hut)}
            for p_, body in files.items():
                Path(t, p_).parent.mkdir(parents=True, exist_ok=True)
                Path(t, p_).write_text(body, encoding="utf-8")
            text = unity.markdown(t)
            # two scripted prefabs of one folder share their folder, one alone keeps its path, scenery is counted
            self.assertIn("- `Assets/Scenes/Town.unity`: no scripts. Places `Assets/Hut.prefab`; Gate1, Gate2 from "
                          "`Assets/Gates/`; 2 more prefabs with no scripts", text)
            # a prefab with no scripts in it or in what it places isn't listed; the hut, placing a gate, is
            self.assertIn("- `Assets/Hut.prefab`: no scripts. Places `Assets/Gates/Gate1.prefab`", text)
            self.assertNotIn("Rock", text)
            self.assertIn("## Prefabs (3)", text)


class Tokens(unittest.TestCase):
    """tokens.py: a run's token use from Claude Code transcripts."""

    def test_replies_counted_once_in_the_window_and_matching_transcripts(self):
        reply = lambda mid, ts, i, cw, cr, o: json.dumps({"type": "assistant", "timestamp": ts, "message": {
            "id": mid, "usage": {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr,
                                 "output_tokens": o}}})
        with tempfile.TemporaryDirectory() as t:
            agents = Path(t, "session", "subagents")
            agents.mkdir(parents=True)
            Path(agents, "agent-a.jsonl").write_text("\n".join([
                json.dumps({"type": "user", "message": {"content": "read ~/topo-maps/game/briefs/core.md"}}),
                reply("m1", "2026-12-05T10:00:00Z", 10, 100, 1000, 5),
                reply("m1", "2026-12-05T10:00:00Z", 10, 100, 1000, 5),      # one reply over two lines
                reply("m2", "2026-12-05T10:30:00Z", 0, 0, 2000, 20),
                reply("m3", "2026-12-05T12:00:00Z", 0, 0, 9000, 90),        # after the window
                "not json"]), encoding="utf-8")
            Path(agents, "agent-b.jsonl").write_text(reply("m9", "2026-12-05T10:10:00Z", 1, 1, 1, 1), encoding="utf-8")
            # the session that led the run sits beside its agents' folder and mentions the map too
            Path(t, "session.jsonl").write_text("\n".join([
                json.dumps({"type": "user", "message": {"content": "map ~/topo-maps/game"}}),
                reply("lead", "2026-12-05T10:05:00Z", 0, 0, 100000, 0)]), encoding="utf-8")
            sys.path.insert(0, PIPE)
            import tokens
            files = tokens.transcripts([os.path.join(t, "session")])
            self.assertEqual(len(files), 2)
            c = tokens.count(files, match="topo-maps/game", until="2026-12-05T11")
            self.assertEqual((c["total"], c["cache_read"], c["output"], c["transcripts"], c["replies"]),
                             (3135, 3000, 25, 1, 2))
            # the command line writes the field into gallery.json, saying it covers only the agents
            gallery = Path(t, "gallery.json")
            gallery.write_text(json.dumps({"name": "Game"}), encoding="utf-8")
            run = lambda *args: subprocess.run([sys.executable, "-I", os.path.join(PIPE, "tokens.py"), *args],
                                               capture_output=True, text=True, encoding="utf-8")
            # given the whole project folder, --scope agents leaves the lead session out
            r = run(t, "--match", "topo-maps/game", "--scope", "agents", "--gallery", str(gallery))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(gallery.read_text(encoding="utf-8"))["tokens"],
                             {"total": 12225, "cache_read": 12000, "output": 115, "scope": "agents"})
            r = run(t, "--match", "topo-maps/game")
            self.assertEqual(json.loads(r.stdout)["total"], 112225)
            r = run(os.path.join(t, "session.jsonl"), "--scope", "agents")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("no agent transcripts", r.stderr)
            r = subprocess.run([sys.executable, "-I", os.path.join(PIPE, "tokens.py"), t, "--match", "nothing"],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(r.returncode, 0)


class HostileInput(unittest.TestCase):
    """A mapped repository is untrusted: no file in it can stall a scan or have a tool read a file
    outside the snapshot."""

    def setUp(self):
        sys.path.insert(0, PIPE)

    def test_tokenizers_stay_linear_on_unclosed_comments_and_strings(self):
        import depthcheck, routes, skim
        patterns = {"php": routes.PHP_TOKEN, "spring": routes.SPRING_TOKEN,
                    "nest": routes.NEST_TOKEN, "ruby": routes.RUBY_TOKEN, "js": skim.COMMENT_OR_STRING,
                    "go": skim.GO_TOKEN, "depthcheck": depthcheck.QUOTED}
        # retried from every unclosed start, each of these took seconds here and half an hour a megabyte
        for unit in ("/* ", "'\\", '"\\', "`\\", "/\\", "%w[", "%r{", "=begin\n"):
            text = unit * 30000
            for name, pattern in patterns.items():
                with self.subTest(tokens=name, unit=unit):
                    start = time.perf_counter()
                    sum(1 for _ in pattern.finditer(text))
                    self.assertLess(time.perf_counter() - start, 1)
        # an unclosed comment runs to the end of the file, as PHP reads it
        php = "<?php\nRoute::get('/a', f());\n/*\nRoute::get('/b', f());\n"
        self.assertEqual(list(routes._collect_laravel(php, "app/Http/routes.php")),
                         [("GET", "/a", "app/Http/routes.php:2")])

    def test_express_mount_scanner_stays_linear_on_unclosed_input(self):
        import routes
        cases = {
            "unclosed paren": "app.use('/a', (\n" * 10000,
            "unclosed double quote": 'app.use(\'/a\', "x' * 10000,
            "unclosed single quote": "app.use('/a', 'x" * 10000,
            "unclosed template": "app.use('/a', `x\n" * 10000,
            "unclosed block comment": "app.use('/a', /* \n" * 10000,
            "unclosed regex": "const r = /abc\n" * 10000 + "app.use('/a', (\n",
            "unclosed regex in mount": "app.use('/a', /abc\n" * 10000,
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                start = time.perf_counter()
                self.assertEqual(list(routes._js_mounts(text)), [])
                self.assertLess(time.perf_counter() - start, 1)

    def test_nestjs_reader_stays_linear_on_unclosed_calls(self):
        import routes
        n = 20000
        controller = "@Controller('a')\nexport class A {\n"
        cases = {
            # read to the end of the file from each call, this took time and memory square to its size
            "global prefix": (lambda: routes._nest_global_prefix(["app.setGlobalPrefix(\n" * n]), ""),
            "method": (lambda: routes._collect_nest(controller + "@Get(\n" * n, "a.ts"), []),
            "controller": (lambda: routes._collect_nest("@Controller({ path: [\n" * n, "a.ts"), []),
        }
        for name, (scan, expected) in cases.items():
            with self.subTest(case=name):
                start = time.perf_counter()
                self.assertEqual(scan(), expected)
                self.assertLess(time.perf_counter() - start, 1)

    def test_aspnet_reader_stays_linear_on_unclosed_generics(self):
        import routes
        n = 20000

        def limited(scan):   # comparing every class with every other has to stop at the limit
            with unittest.mock.patch.object(routes, "ASPNET_STEPS", 50_000):
                return scan()

        app = "var app = builder.Build();\n"
        cases = {
            "unbalanced tuples": (lambda: routes._collect_aspnet(
                '[Route("api")]\nclass C {\n' + 'Task<(int, int)> Get();\n' * n + "}\n", "C.cs"), []),
            "unclosed generics": (lambda: routes._collect_aspnet(
                '[Route("api")]\nclass C {\n' + 'Task<(' * n, "C.cs"), []),
            "closing brackets only": (lambda: routes._collect_aspnet(
                '[Route("api")]\nclass C {\n' + '>(' * n, "C.cs"), []),
            "long line of base classes": (lambda: routes._collect_aspnet(
                "".join(f"class C{i} : C{i + 1} {{ }}\n" for i in range(n)), "C.cs"), []),
            "many classes with one name": (lambda: routes._collect_aspnet(
                "class A : B { }\nclass B { }\n" * n, "C.cs"), []),
            "nested namespaces": (lambda: routes._collect_aspnet("namespace A {" * n, "C.cs"), []),
            "a namespace for each class": (lambda: len(routes._collect_aspnet("".join(
                f"namespace A{i} {{ class X : B {{ }} class B {{ }} }}\n" for i in range(n // 4)), "C.cs")), 0),
            "base classes in other namespaces": (lambda: limited(lambda: len(routes._collect_aspnet("".join(
                f"namespace A{i} {{ class X : B {{ }} }}\nnamespace B{i} {{ class B {{ }} }}\n"
                for i in range(n // 2)), "C.cs"))), 0),
            "constants that double": (lambda: routes._collect_aspnet(
                'class C { const string A0 = "aaaaaaaa";\n' + "".join(
                    f"const string A{i + 1} = A{i} + A{i};\n" for i in range(n)) + "[HttpGet(A19)] int G() => 1; }",
                "C.cs"), []),
            "constants in every class": (lambda: len(routes._collect_aspnet(
                'namespace N { class P { const string A = "a"; } }\n[Route(P.A)] class C { }\n' * (n // 4),
                "C.cs")), 0),
            "an import for each class": (lambda: routes._collect_aspnet(
                "".join(f"using A{i};\n" for i in range(n)) + "class C { }\n" * n, "C.cs"), []),
            "constants in a long namespace": (lambda: routes._collect_aspnet(
                "namespace " + ".".join("a" * 499) + " {" + 'class P { const string A = "a"; }\n' * (n // 10)
                + "".join(f"[Route(x.a.P.A)] class C{i} {{ }}\n" for i in range(n // 10)) + "}", "C.cs"), []),
            "one long expression": (lambda: routes._collect_aspnet(
                'class C { const string A = "aaaaaaaa"; [HttpGet(A' + " + A" * n + ")] int G() => 1; }", "C.cs"), []),
            "open holes": (lambda: routes._collect_aspnet(
                'class C { [HttpGet($"' + "{a" * n + '")] int G() => 1; }', "C.cs")[1:], []),
            "every method in every class": (lambda: len(routes._collect_aspnet(
                "abstract class B {" + '[HttpGet("a")] int G() => 1;\n' * 5000 + "}"
                + "class D : B { }\n" * 5000, "C.cs")) <= routes.ASPNET_STEPS, True),
            "imported classes": (lambda: limited(lambda: routes._collect_aspnet(
                "".join(f"using static A{i}.B;\n" for i in range(n))
                + "".join(f"class C{i} {{ [HttpGet(x{i})] int G() => 1; }}\n" for i in range(n // 10)), "C.cs")), []),
            "nested map calls": (lambda: routes._collect_aspnet(app + "app.MapGet(" * (n // 2), "C.cs"), []),
            "a chain of groups": (lambda: routes._collect_aspnet(
                app + "app" + '.MapGroup("a")' * (n // 2) + '.MapGet("x", 1);', "C.cs"), []),
            "a group set again and again": (lambda: routes._collect_aspnet(
                app + 'app = app.MapGroup("a");\n' * (n // 4) + 'app.MapGet("x", 1);', "C.cs"), []),
            "methods in methods": (lambda: routes._collect_aspnet(
                "class C { " + "A B(WebApplication a) => " * (n // 4), "C.cs"), []),
            "groups that double": (lambda: limited(lambda: len(routes._collect_aspnet("class C {" + "".join(
                f'void F{i}(WebApplication a) {{ F{i + 1}(a.MapGroup("a")); F{i + 1}(a.MapGroup("b")); }}\n'
                for i in range(n // 40)) + "}", "C.cs"))), 0),
            "one method name in every class": (lambda: limited(lambda: len(routes._collect_aspnet(
                'class C { void F(WebApplication a) { m.F(a); a.MapGet("x", 1); } }\n' * (n // 8), "C.cs"))), 0),
        }
        for name, (scan, expected) in cases.items():
            with self.subTest(case=name):
                start = time.perf_counter()
                self.assertEqual(scan(), expected)
                self.assertLess(time.perf_counter() - start, 1)

    def test_rails_reader_stays_linear_on_odd_input(self):
        import routes
        n = 20000
        cases = {
            "unclosed calls": "get(\n" * n,
            "unclosed blocks": "namespace :a do\n" * n,
            "blocks repeated for two names": "resources :a, :b, only: [] do\n" * n,
            "ends without a block": "end\n" * n,
            "conditions": "if a\n" * n,
            "optional parts": 'get "' + "(/:a)" * n + '"\n',
            "concerns that use each other": "concern :a do\nconcerns :a, :b\nend\nconcern :b do\nconcerns :b, :a\nend\n"
                                            "resources :c, only: [], concerns: :a\n",
            "a long list of concerns": "concern :a do\nconcerns %i[" + "a " * n + "]\nend\n"
                                       "resources :c, only: [], concerns: :a\n",
            "a large concern, used often": "concern :a do\n" + "mount A\n" * n + "end\n"
                                           + "resources :c, only: [], concerns: :a\n" * n,
            "a long list of actions": "scope only: %i[" + "a " * n + "] do\n" + "resources :b\n" * n,
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                start = time.perf_counter()
                self.assertEqual(routes._collect_rails("Rails.application.routes.draw do\n" + text, "r.rb"), [])
                self.assertLess(time.perf_counter() - start, 2)

    def test_routes_cite_lines_without_recounting_the_file(self):
        import routes
        # counted from the top for each route, these took seconds; each still cites its own line
        n = 40000
        cases = {
            "laravel": lambda: list(routes._collect_laravel("<?php\n" + "Route::get('/a', f());\n" * n, "web.php")),
            "spring": lambda: list(routes._collect_spring(
                "@RestController\nclass C {\n" + '@GetMapping("/a") void a() {}\n' * n + "}\n", "C.java")),
            "aspnet": lambda: list(routes._collect_aspnet(
                '[Route("api")]\nclass C {\n' + '[HttpGet("/a")] void a() {}\n' * n + "}\n", "C.cs")),
            "rails": lambda: routes._collect_rails(
                "Rails.application.routes.draw do\n" + 'get "a"\n' * n + "end\n", "routes.rb"),
        }
        for name, scan in cases.items():
            with self.subTest(framework=name):
                start = time.perf_counter()
                rows = scan()
                self.assertLess(time.perf_counter() - start, 2)
                self.assertEqual(len(rows), n)
                self.assertEqual((rows[0][2], rows[-1][2]), {"laravel": ("web.php:2", f"web.php:{n + 1}"),
                                                             "spring": ("C.java:3", f"C.java:{n + 2}"),
                                                             "aspnet": ("C.cs:3", f"C.cs:{n + 2}"),
                                                             "rails": ("routes.rb:2", f"routes.rb:{n + 1}")}[name])

    def test_skim_reads_a_large_file_once(self):
        import skim
        # each of these went back over the whole file for every export, import or comment, and took
        # seconds here and minutes at 20,000; each still reads the same symbols, imports and lines
        n = 8000
        with tempfile.TemporaryDirectory() as t:
            def write(name, text):
                Path(t, name).write_text(text, encoding="utf-8")
                return os.path.join(t, name)
            ts = write("a.ts", "".join(f"/** Doc {i}. */\nexport function f{i}() {{}}\n" for i in range(n)))
            ts_imports = write("b.ts", "import x from './c'\n" * 5 * n)
            go = write("b.go", "package a\n" + "".join(f'import x{i} "p/{i}"\n' for i in range(n)))
            # (scan, what to compare of a row, rows, first, last)
            cases = {
                "ts exports": (lambda: skim.script_module(ts, [])[1], lambda r: (r[0], r[4]),
                               n, ("f0", 2), (f"f{n - 1}", 2 * n)),
                "ts imports": (lambda: skim.script_module(ts_imports, [ts_imports, write("c.ts", "")])[2],
                               lambda r: r[0], 5 * n, 1, 5 * n),
                "go imports": (lambda: skim.go_file(go)[2], tuple, n, (2, "p/0"), (n + 1, f"p/{n - 1}")),
                "go comments": (lambda: skim.go_file(write("c.go", "package a\n" + "/**/" * 60000 + "\n"))[1],
                                tuple, 0, None, None),
            }
            for name, (scan, pick, count, first, last) in cases.items():
                with self.subTest(case=name):
                    started = time.perf_counter()
                    rows = scan()
                    self.assertLess(time.perf_counter() - started, 1)
                    self.assertEqual(len(rows), count)
                    if rows:
                        self.assertEqual((pick(rows[0]), pick(rows[-1])), (first, last))

    def test_skim_imports_may_bind_names_that_hold_a_keyword(self):
        import skim
        for src in ("export {import as y} from './x'", "import {export as y} from './x'",
                    "export { default as import } from './x'", "import $import from './x'"):
            with self.subTest(source=src):
                self.assertEqual([m.group("a") for m in skim.SCRIPT_IMPORT.finditer(src)], ["./x"])

    def test_routes_skip_linked_files(self):
        import routes
        with tempfile.TemporaryDirectory() as t:
            Path(t, "outside.php").write_text("<?php Route::get('/outside', f());\n", encoding="utf-8")
            app = Path(t, "app")
            Path(app, "app", "Http").mkdir(parents=True)
            Path(app, "app", "Http", "routes.php").write_text("<?php Route::get('/inside', f());\n", encoding="utf-8")
            Path(app, "legacy", "app", "Http").mkdir(parents=True)
            try:
                os.symlink(Path(t, "outside.php"), Path(app, "legacy", "app", "Http", "routes.php"))
            except (OSError, NotImplementedError):
                self.skipTest("this machine cannot make symbolic links")
            self.assertEqual([row[1] for row in routes.collect(str(app))], ["/inside"])

    def test_extract_writes_files_and_folders_only(self):
        import checkout
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            def add(name, kind=tarfile.REGTYPE, link="", data=b"x = 1\n"):
                info = tarfile.TarInfo(name)
                info.type, info.linkname = kind, link
                info.size = len(data) if kind == tarfile.REGTYPE else 0
                tar.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
            add("src", tarfile.DIRTYPE)
            add("src/a.py")
            add("src/up.py", tarfile.SYMTYPE, "../../outside.py")
            add("src/abs.py", tarfile.SYMTYPE, os.path.abspath(__file__))
            add("src/inside.py", tarfile.SYMTYPE, "a.py")
            add("src/hard.py", tarfile.LNKTYPE, "src/a.py")
            add("../escape.py")
        with tempfile.TemporaryDirectory() as t:
            dest = os.path.join(t, "checkout")
            os.makedirs(dest)
            checkout.extract(buf.getvalue(), dest)
            written = sorted(os.path.relpath(os.path.join(d, f), dest).replace(os.sep, "/")
                             for d, dirs, fs in os.walk(dest) for f in fs + [x for x in dirs if os.path.islink(os.path.join(d, x))])
            self.assertEqual(written, ["src/a.py"])
            self.assertFalse(os.path.lexists(os.path.join(t, "escape.py")))


class Skim(unittest.TestCase):
    """skim.py on TypeScript: doc comments, documented exports and relative imports, into a slice that
    validates against the files and builds."""

    def test_skim_go(self):
        with tempfile.TemporaryDirectory() as t:
            repo = Repo(os.path.join(t, "app"))
            repo.write("go.mod", "module example.org/shop\n")
            repo.write("main.go", '// Package main runs the shop.\npackage main\nimport (\n'
                       '    s "example.org/shop/store"\n    _ "example.org/shop/other"\n    "fmt"\n)\n'
                       '// Start opens the store.\nfunc Start() { fmt.Println(s.Open()) }\n'
                       'var sample = `\n// Fake is an example.\nfunc Fake() {}\n`\n')
            repo.write("store/doc.go", "/* Package store keeps orders. */\npackage store\n")
            repo.write("store/data.go", "package store\n// Order holds an item.\ntype Order struct {}\n"
                       "// Open returns an order.\nfunc Open() Order { return Order{} }\n"
                       "// Save writes an order.\nfunc (o *Order) Save() {}\n"
                       "type (\n    // ID identifies an order.\n    ID int\n)\n"
                       "// hidden is internal.\nfunc hidden() {}\nfunc Missing() {}\n"
                       "// Detached is not documentation.\n\nfunc Detached() {}\n")
            repo.write("store/data_test.go", "package store\n")
            repo.write("vendor/lib/lib.go", "package lib\n")
            repo.write("other/go.mod", "module example.org/shop/other\n")
            repo.write("other/lib.go", "package other\n")
            repo.commit()
            m = Path(t, "map")
            (m / "parts").mkdir(parents=True)
            (m / "topo.config.json").write_text(json.dumps({
                "title": "Shop", "regions": [{"id": "app:shop", "rect": [0, 0, 100, 100]}]}), encoding="utf-8")
            (m / "skeleton.json").write_text(json.dumps({"nodes": [
                {"id": "app:shop", "name": "Shop", "kind": "app", "summary": "The shop."}]}), encoding="utf-8")
            out = m / "parts" / "shop.json"
            r = tool("skim.py", repo.root, ".", "--parent", "app:shop", "--id-prefix", "shop", "--out", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            data = json.loads(out.read_text(encoding="utf-8"))
            by = {n["id"]: n for n in data["nodes"] if n["id"].startswith("f:")}
            self.assertEqual(set(by), {"f:main.go", "f:main.go#Start", "f:store/doc.go", "f:other/lib.go",
                                       "f:store/data.go", "f:store/data.go#Open", "f:store/data.go#Order",
                                       "f:store/data.go#ID", "f:store/data.go#Order.Save"})
            self.assertEqual(by["f:store/doc.go"]["summary"], "Package store keeps orders.")
            self.assertEqual(by["f:store/data.go#Open"]["signature"], "func Open() Order")
            self.assertEqual(by["f:store/data.go#Order"]["paths"], ["store/data.go:3"])
            self.assertEqual(data["edges"], [{"from": "f:main.go", "to": "f:store/doc.go", "kind": "calls",
                                              "label": "imports", "evidence": "main.go:4"}])
            for r in (tool("validate.py", m, "--repo", repo.root), tool("build.py", m, "--out", m / "index.html")):
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_skimmed_typescript_folder_validates_and_builds(self):
        with tempfile.TemporaryDirectory() as t:
            files = {
                "web/src/index.ts": "/** The shop's web client: carts, checkout and the API it calls. */\n\n"
                                    "export { Cart } from './cart/index.js'\nexport * from \"./api\"\n",
                "web/src/api.ts": "/*! (c) Example. MIT license */\n/* eslint-disable no-console */\n"
                                  "/**\n * @file Talks to the shop's REST API.\n *\n * Every call goes through request().\n */\n"
                                  "import { log } from './log'\nimport express from 'express'   // a package: no edge\n\n"
                                  "/** Sends a request and parses the JSON it returns. */\n"
                                  "export async function request<T>(path: string, init?: RequestInit): Promise<T> {\n"
                                  "  return (await fetch(path, init)).json()\n}\n\n"
                                  "/**\n * Lists the orders of a customer.\n * @param id the customer\n */\n"
                                  "export const listOrders = async (id: string) => request(`/orders?c=${id}`)\n\n"
                                  "export function undocumented() {}\n/** Private by convention. */\nexport function _hidden() {}\n",
                "web/src/log.ts": "/** Writes a line to the console. */\nexport function log(msg: string) { console.log(msg) }\n",
                "web/src/cart/index.ts": "// Carts: what a shopper is about to buy.\n\nexport { Cart } from './cart'\n",
                "web/src/cart/cart.ts": "import { request } from '../api.js'\n\n/** A shopper's cart, kept on the server. */\n"
                                        "@sealed\nexport class Cart extends Base<{ id: string }> {\n  add() { return request('/cart') }\n}\n",
                "web/src/cart/cart.test.ts": "/** Tests. */\nexport function testCart() {}\n",
                "web/src/types.d.ts": "/** Declarations. */\nexport declare function declared(): void\n",
            }
            for rel, text in files.items():
                Path(t, "app", rel).parent.mkdir(parents=True, exist_ok=True)
                Path(t, "app", rel).write_text(text, encoding="utf-8")
            sys.path.insert(0, PIPE)
            import skim
            nodes, edges = skim.skim(os.path.join(t, "app"), ["web/src"], prefix="", parent="app:web", id_prefix="web")
            by = {n["id"]: n for n in nodes}
            self.assertEqual(sorted(i for i in by if i.startswith("f:")), [
                "f:web/src/api.ts", "f:web/src/api.ts#listOrders", "f:web/src/api.ts#request",
                "f:web/src/cart/cart.ts", "f:web/src/cart/cart.ts#Cart", "f:web/src/cart/index.ts",
                "f:web/src/index.ts", "f:web/src/log.ts", "f:web/src/log.ts#log"])   # no tests, declarations,
            # undocumented or _ exports
            # the module doc: past a license and a tool directive, its @file text; a comment right on a
            # declaration documents that, not the module
            self.assertEqual(by["f:web/src/api.ts"]["summary"], "Talks to the shop's REST API.")
            self.assertEqual(by["f:web/src/log.ts"]["summary"], "log.ts (no doc comment).")
            self.assertEqual(by["f:web/src/log.ts#log"]["summary"], "Writes a line to the console.")
            self.assertEqual(by["f:web/src/api.ts#request"]["signature"],
                             "async function request<T>(path: string, init?: RequestInit): Promise<T>")
            self.assertEqual(by["f:web/src/api.ts#listOrders"]["summary"], "Lists the orders of a customer.")
            self.assertEqual(by["f:web/src/cart/cart.ts#Cart"]["paths"], ["web/src/cart/cart.ts:5"])
            self.assertEqual(by["f:web/src/cart/cart.ts#Cart"]["signature"], "class Cart extends Base<{ id: string }>")
            # a folder's doc comes from its index file
            self.assertEqual(by["web.web-src-cart"]["summary"], "Carts: what a shopper is about to buy.")
            self.assertEqual(sorted((e["from"][2:], e["to"][2:], e["evidence"]) for e in edges), [
                ("web/src/api.ts", "web/src/log.ts", "web/src/api.ts:8"),
                ("web/src/cart/cart.ts", "web/src/api.ts", "web/src/cart/cart.ts:1"),   # '../api.js' is api.ts
                ("web/src/cart/index.ts", "web/src/cart/cart.ts", "web/src/cart/index.ts:3"),
                ("web/src/index.ts", "web/src/api.ts", "web/src/index.ts:4"),
                ("web/src/index.ts", "web/src/cart/index.ts", "web/src/index.ts:3")])
            # the slice validates against the files it cites, and the map builds
            m = os.path.join(t, "map")
            os.makedirs(os.path.join(m, "parts"))
            Path(m, "topo.config.json").write_text(json.dumps({"title": "Web", "regions": [{"id": "app:web", "rect": [0, 0, 100, 100]}]}), encoding="utf-8")
            Path(m, "skeleton.json").write_text(json.dumps({"nodes": [{"id": "app:web", "name": "Web", "kind": "app", "summary": "The web client."}]}), encoding="utf-8")
            r = tool("skim.py", os.path.join(t, "app"), "web/src", "--parent", "app:web", "--id-prefix", "web",
                     "--out", os.path.join(m, "parts", "web.json"))
            self.assertEqual(r.returncode, 0, r.stderr)
            r = tool("validate.py", m, "--repo", os.path.join(t, "app"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = tool("build.py", m, "--out", os.path.join(t, "index.html"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(os.path.getsize(os.path.join(t, "index.html")) > 0)


class Analysis(unittest.TestCase):
    def test_the_engine_and_people_calling_in_are_not_coupling(self):
        node = lambda i, p, k, n=None: {"id": i, "parent": p, "kind": k, "name": n or i, "summary": "x"}
        edge = lambda a, b, k="calls": {"from": a, "to": b, "kind": k}
        data = {"meta": {"title": "Game"}, "flows": [], "nodes": [
            node("app:g", None, "app", "Game"), node("g.loop", "app:g", "group", "Loop"), node("g.ui", "app:g", "group", "UI"),
            node("f:a.cs", "g.loop", "module"), node("f:b.cs", "g.ui", "module"), node("ext", None, "group"),
            node("ext.hosting", "ext", "group", "Engine"), node("ext.people", "ext", "group", "People"),
            node("ext.data", "ext", "group", "Data"), node("x:unity", "ext.hosting", "external", "Unity"),
            node("x:player", "ext.people", "external", "Player"), node("x:db", "ext.data", "external", "DB")],
            "edges": [edge("x:unity", "f:a.cs"), edge("x:unity", "f:b.cs"), edge("x:player", "f:b.cs"), edge("f:a.cs", "x:unity"),
                      edge("f:a.cs", "f:b.cs"), edge("f:b.cs", "f:a.cs"), edge("f:a.cs", "x:db", "writes")]}
        with tempfile.TemporaryDirectory() as t:
            Path(t, "topo-data.json").write_text(json.dumps(data), encoding="utf-8")
            r = tool("analyze.py", t)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            text = Path(t, "ANALYSIS.md").read_text(encoding="utf-8")
            coupling = text.split("Coupling between subsystems")[1].split("## 5.")[0]
        self.assertNotIn("\n| Engine |", coupling)          # Unity calling Update is not a dependency of the engine on the game
        self.assertNotIn("\n| People |", coupling)
        self.assertIn("| Loop | Engine | 1 |", coupling)   # the game calling the engine still counts, and is no longer two-way
        self.assertIn("| Loop | Data | 1 |", coupling)
        self.assertIn("Left out: 2 calls into the code from Engine, 1 call into the code from People", coupling)


class Abbrev(unittest.TestCase):
    """validate.py: a box's optional badge (abbrev) is 1 to 3 characters, on a part or the skeleton."""

    def setUp(self):
        import shutil
        self.tmp = tempfile.TemporaryDirectory()
        self.m = os.path.join(self.tmp.name, "m")
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "maps", "saleor")
        shutil.copytree(src, self.m, ignore=shutil.ignore_patterns("dist", "topo-data.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def set_abbrev(self, file, value):
        p = Path(self.m, file)
        d = json.loads(p.read_text(encoding="utf-8"))
        d["nodes"][0]["abbrev"] = value
        p.write_text(json.dumps(d), encoding="utf-8")

    def test_good_and_bad(self):
        part = os.path.join("parts", sorted(os.listdir(os.path.join(self.m, "parts")))[0])
        self.set_abbrev(part, "PB")
        self.set_abbrev("skeleton.json", "P")
        r = tool("validate.py", self.m)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for file, bad in ((part, "ABCD"), ("skeleton.json", " P"), (part, 7)):
            self.set_abbrev(part, "PB")
            self.set_abbrev("skeleton.json", "P")
            self.set_abbrev(file, bad)
            r = tool("validate.py", self.m)
            self.assertNotEqual(r.returncode, 0, f"{file} {bad!r} passed")
            self.assertIn("abbrev must be 1 to 3 characters", r.stdout)

    def test_an_endpoint_named_by_its_long_route_is_not_warned(self):
        part = Path(self.m, "parts", sorted(os.listdir(os.path.join(self.m, "parts")))[0])
        d = json.loads(part.read_text(encoding="utf-8"))
        parent = d["nodes"][0]["id"]
        route = "POST /category/{categoryID}/feed/{feedID}/mark-all-as-read"
        d["nodes"] += [{"id": f"ep:svc {route}", "parent": parent, "kind": "endpoint", "name": route,
                        "summary": "Marks a feed read."},
                       {"id": "ep:svc GET /a", "parent": parent, "kind": "endpoint", "name": "A name that runs on for well over forty-eight characters",
                        "summary": "Reads a."}]
        part.write_text(json.dumps(d), encoding="utf-8")
        r = tool("validate.py", self.m)
        self.assertNotIn(f"{route}: name longer", r.stdout)
        self.assertIn("ep:svc GET /a: name longer than 48 chars", r.stdout)

    def test_decisions(self):
        cfg = Path(self.m, "topo.config.json")
        base = json.loads(cfg.read_text(encoding="utf-8"))
        node = json.loads(Path(self.m, "skeleton.json").read_text(encoding="utf-8"))["nodes"][0]["id"]
        cfg.write_text(json.dumps({**base, "decisions": [{"title": "Keep one gateway", "node": node, "status": "agreed"}]}), encoding="utf-8")
        r = tool("validate.py", self.m)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for bad in ([{"detail": "no title"}], [{"title": "Unknown box", "node": "nowhere.at.all"}], {"title": "not a list"}):
            cfg.write_text(json.dumps({**base, "decisions": bad}), encoding="utf-8")
            r = tool("validate.py", self.m)
            self.assertNotEqual(r.returncode, 0, f"{bad!r} passed")
            self.assertIn("decisions", r.stdout)


class AnyMethod(unittest.TestCase):
    """validate.py and build.py: a route routes.py declares for ANY method (a Django view) is a valid reference, and
    a caller's exact method reaches it."""

    def setUp(self):
        import shutil
        self.tmp = tempfile.TemporaryDirectory()
        self.m = os.path.join(self.tmp.name, "m")
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "maps", "saleor")
        shutil.copytree(src, self.m, ignore=shutil.ignore_patterns("dist", "topo-data.json"))
        api = Path(self.m, "parts", "core-api.json")
        d = json.loads(api.read_text(encoding="utf-8"))
        d["nodes"].append({"id": "ep:api ANY /shop/{s}/", "parent": "core.api.endpoints", "name": "ANY /shop/{s}/",
                           "kind": "endpoint", "summary": "A shop page.", "paths": ["saleor/saleor/urls.py:18"]})
        api.write_text(json.dumps(d), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def add_edges(self, *targets):
        p = Path(self.m, "parts", "dash-shell.json")
        d = json.loads(p.read_text(encoding="utf-8"))
        d["edges"] += [{"from": "dash.sh.boot", "to": t, "kind": "http", "label": "calls the shop",
                        "evidence": "saleor-dashboard/src/index.tsx:138"} for t in targets]
        p.write_text(json.dumps(d), encoding="utf-8")

    def test_a_reference_to_an_any_route_is_valid(self):
        self.add_edges("ep:api ANY /shop/{s}/")
        r = tool("validate.py", self.m)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_route_served_for_any_method_matches_every_method(self):
        self.add_edges("ep:api GET /shop/x/", "ep:api POST /shop/{id}")
        r = tool("build.py", self.m, "--out", os.path.join(self.tmp.name, "index.html"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("/shop/", r.stdout)   # neither reference is listed as unresolved
        edges = json.loads(Path(self.m, "topo-data.json").read_text(encoding="utf-8"))["edges"]
        self.assertEqual(sum(1 for e in edges if e["from"] == "dash.sh.boot" and e["to"] == "ep:api ANY /shop/{s}/"), 1)
        self.assertIn("'edge_ep-any': 2", r.stdout)


class WholeFiles(unittest.TestCase):
    """build.py: whoever reads a map while it is rebuilt gets the old file or the new one, never half of one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.m = os.path.join(self.tmp.name, "m")
        os.makedirs(os.path.join(self.m, "parts"))
        self.write("topo.config.json", {"title": "Shop"})
        self.skeleton("The shop.")
        self.data, self.page = Path(self.m, "topo-data.json"), Path(self.m, "dist", "index.html")
        r = tool("build.py", self.m)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, doc):
        Path(self.m, name).write_text(json.dumps(doc), encoding="utf-8")

    def skeleton(self, summary):
        self.write("skeleton.json", {"nodes": [{"id": "app:shop", "name": "Shop", "kind": "app", "summary": summary}]})

    def left_over(self):
        return [f for _, _, files in os.walk(self.m) for f in files if f.endswith(".tmp")]

    def write_whole(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("topo_build", os.path.join(PIPE, "build.py"))
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        return build.write_whole

    def test_a_write_that_fails_midway_leaves_the_old_files(self):
        before = self.data.read_bytes(), self.page.read_bytes()
        self.skeleton("Half a character: \ud800")   # valid JSON to read, impossible to write as UTF-8
        r = tool("build.py", self.m)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("UnicodeEncodeError", r.stderr)
        self.assertEqual((self.data.read_bytes(), self.page.read_bytes()), before)
        self.assertEqual(self.left_over(), [])

    def test_a_rebuild_replaces_the_files_instead_of_writing_into_them(self):
        # a second name for each old file stands for a reader that has it open
        for path in (self.data, self.page):
            old = path.read_bytes()
            os.link(path, f"{path}.old")
            self.skeleton(f"The shop, rebuilt for {path.name}.")
            r = tool("build.py", self.m)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(Path(f"{path}.old").read_bytes(), old)
            self.assertIn(f"rebuilt for {path.name}", path.read_text(encoding="utf-8"))
        self.assertEqual(self.left_over(), [])

    def test_two_builds_at_once_do_not_share_a_temporary_file(self):
        write_whole = self.write_whole()

        def slow(f):
            f.write("slow, ")
            write_whole(str(self.data), lambda g: g.write("quick"))   # a second build starts and ends meanwhile
            self.assertEqual(self.data.read_text(encoding="utf-8"), "quick")
            f.write("whole")
        write_whole(str(self.data), slow)
        self.assertEqual(self.data.read_text(encoding="utf-8"), "slow, whole")
        self.assertEqual(self.left_over(), [])

    def test_git_ignores_the_temporary_file_of_a_killed_build(self):
        names = []
        for path in (self.data, self.page):
            self.write_whole()(str(path), lambda f: names.extend(self.left_over()))
        self.assertEqual(len(names), 2)
        repo = Repo(os.path.join(self.tmp.name, "repo"))
        repo.write(".gitignore", Path(PIPE, "..", ".gitignore").read_text(encoding="utf-8"))
        repo.write(f"maps/shop/{names[0]}", "{}")
        repo.write(f"maps/shop/dist/{names[1]}", "<html>")
        self.assertEqual(sh(repo.root, "git", "status", "--porcelain", "-uall").split(), ["??", ".gitignore"])

    @unittest.skipIf(os.name == "nt", "file modes and symbolic links as on macOS and Linux")
    def test_a_rebuild_keeps_the_mode_and_a_symbolic_link(self):
        real = Path(self.tmp.name, "real.html")
        os.replace(self.page, real)
        os.chmod(real, 0o640)
        os.symlink(real, self.page)
        self.skeleton("The shop, rebuilt.")
        r = tool("build.py", self.m)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.page.is_symlink())
        self.assertIn("The shop, rebuilt.", real.read_text(encoding="utf-8"))
        self.assertEqual(real.stat().st_mode & 0o777, 0o640)


class Features(unittest.TestCase):
    """features.py: the feature tree's check, its derived statuses, the reference list's searches, and build.py embedding it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.m = os.path.join(self.tmp.name, "m")
        os.makedirs(self.m)
        self.co = os.path.join(self.m, "checkout")
        os.makedirs(os.path.join(self.co, "shop"))
        Path(self.co, "shop", "cart.py").write_text("def add_line(): ...\n\ndef save_for_later(cart): ...\n", encoding="utf-8")
        nodes = [
            {"id": "app:shop", "kind": "app", "name": "Shop"},
            {"id": "shop.cart", "parent": "app:shop", "kind": "group", "name": "Cart", "summary": "s"},
            {"id": "f:shop/cart.py", "parent": "shop.cart", "kind": "module", "name": "Cart lines", "summary": "s"},
            {"id": "f:shop/cart.py#add_line", "parent": "f:shop/cart.py", "kind": "function", "name": "add_line()"},
            {"id": "f:shop/gift.py", "parent": "shop.cart", "kind": "module", "name": "Gift cards", "summary": "s", "status": "partial"},
            {"id": "ep:shop POST /cart", "parent": "shop.cart", "kind": "endpoint", "name": "POST /cart"},
            {"id": "f:shop/docs.md", "parent": "app:shop", "kind": "doc", "name": "Loyalty", "summary": "s", "source": "docs"}]
        flows = [{"id": "flow.add", "name": "Add a line", "steps": [{"node": "ep:shop POST /cart"}, {"node": "f:shop/cart.py#add_line"}]}]
        self.data = {"meta": {"title": "Shop"}, "nodes": nodes, "edges": [], "flows": flows}
        Path(self.m, "topo-data.json").write_text(json.dumps(self.data), encoding="utf-8")
        self.doc = {"features": [
            {"id": "feat.cart", "name": "Cart", "summary": "Shoppers build a cart."},
            {"id": "feat.cart.lines", "parent": "feat.cart", "name": "Cart lines", "summary": "Add lines.",
             "entry": ["ep:shop POST /cart"], "boxes": ["f:shop/cart.py"], "flows": ["flow.add"]},
            {"id": "feat.cart.gift", "parent": "feat.cart", "name": "Gift cards", "summary": "Pay with a gift card.",
             "boxes": ["f:shop/gift.py"]},
            {"id": "feat.loyalty", "name": "Loyalty", "summary": "Points.", "boxes": ["f:shop/docs.md"]}],
            "reference": {"name": "Roadmap", "items": [
                {"text": "Gift cards", "state": "matched", "feature": "feat.cart.gift"},
                {"text": "Saved carts", "state": "not found", "searched": ["save for later", "saved cart"]},
                {"text": "Wishlists", "state": "not found", "searched": ["wishlist"]},
                {"text": "Marketplace", "state": "out of scope"}]}}

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, doc):
        Path(self.m, "features.json").write_text(json.dumps(doc), encoding="utf-8")
        return tool("features.py", "check", self.m)

    def test_a_good_tree_and_what_it_derives(self):
        r = self.run_check(self.doc)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("endpoints claimed by a feature: 1/1", r.stdout)
        self.assertIn("1 matched, 1 not found, 1 to check by hand, 1 out of scope", r.stdout)
        saved = json.loads(Path(self.m, "features.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["reference"]["items"][1]["found"], ["checkout/shop/cart.py:3"])
        self.assertNotIn("found", saved["reference"]["items"][2])
        sys.path.insert(0, PIPE)
        import features
        block = features.embed(self.data, saved)
        st = {f["id"]: (f["status"], f["count"]) for f in block["features"]}
        self.assertEqual(st["feat.cart.lines"], ("built", 3))     # the endpoint, the module and its function
        self.assertEqual(st["feat.cart.gift"][0], "partial")
        self.assertEqual(st["feat.cart"][0], "partial")           # an area takes its features' statuses
        self.assertEqual(st["feat.loyalty"][0], "docs")
        self.assertEqual([i["state"] for i in block["reference"]["items"]], ["matched", "check", "not found", "out of scope"])

    def test_errors(self):
        bad = [
            ("cites 'f:nowhere.py'", lambda d: d["features"][1]["boxes"].append("f:nowhere.py")),
            ("names flow 'flow.none'", lambda d: d["features"][1]["flows"].append("flow.none")),
            ("cites at least one box", lambda d: d["features"][2].pop("boxes")),
            ("at most 3", lambda d: d["features"].append({"id": "feat.cart.gift.a.b", "parent": "feat.cart.gift.a", "name": "x", "summary": "x", "boxes": ["f:shop/gift.py"]}) or d["features"].append({"id": "feat.cart.gift.a", "parent": "feat.cart.gift", "name": "x", "summary": "x"})),
            ("starts with \"feat.\"", lambda d: d["features"][3].update(id="loyalty")),
            ("names the feature that covers it", lambda d: d["reference"]["items"][0].pop("feature")),
            ("lists the terms searched for", lambda d: d["reference"]["items"][2].pop("searched")),
            ("a name of 1 to 48", lambda d: d["features"][0].update(name="x" * 49)),
        ]
        for msg, change in bad:
            doc = json.loads(json.dumps(self.doc))
            change(doc)
            r = self.run_check(doc)
            self.assertNotEqual(r.returncode, 0, msg)
            self.assertIn(msg, r.stdout)

    def test_unclaimed_entry_points_fail(self):
        doc = json.loads(json.dumps(self.doc))
        doc["features"][1]["entry"] = []
        doc["features"][1]["boxes"] = ["f:shop/gift.py"]
        doc["features"][1]["flows"] = []
        r = self.run_check(doc)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unclaimed: ep:shop POST /cart", r.stdout)
        self.assertIn("unclaimed: flow.add", r.stdout)

    def test_brief_lists_the_map_and_the_reference(self):
        ref = Path(self.tmp.name, "roadmap.md")
        ref.write_text("# Roadmap\n- Saved carts\n- [ ] Wishlists\n1. Gift cards\n", encoding="utf-8")
        r = tool("features.py", "brief", self.m, "--reference", str(ref))
        self.assertEqual(r.returncode, 0, r.stderr)
        for want in ("- Saved carts", "- Wishlists", "- Gift cards", "ep:shop POST /cart", "flow.add: Add a line",
                     "f:shop/gift.py (module) Gift cards [partial]", "[docs only]"):
            self.assertIn(want, r.stdout)
        self.assertNotIn("add_line()", r.stdout.split("## The map")[1])   # symbols are left out


class SymCheck(unittest.TestCase):
    """symcheck.py: a short name counts as declared by a Go `type` line, and not by an unrelated line."""

    def test_short_go_type_declarations_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            m, repo = os.path.join(tmp, "m"), os.path.join(tmp, "repo")
            os.makedirs(m)
            os.makedirs(os.path.join(repo, "src"))
            lines = [f"// filler {i}" for i in range(1, 101)]
            lines[49] = "type S3 struct {"          # line 50
            lines[69] = "type S3 interface {"       # line 70
            lines[89] = "\tx := S3{}"               # line 90: names S3 but declares nothing
            Path(repo, "src", "s3.go").write_text("\n".join(lines) + "\n", encoding="utf-8")
            nodes = [
                {"id": "f:src/s3.go#S3", "kind": "function", "paths": ["src/s3.go:50-62"]},
                {"id": "f:src/s3.go#S3", "kind": "function", "paths": ["src/s3.go:70-80"]},
                {"id": "f:src/s3.go#S3", "kind": "function", "paths": ["src/s3.go:90-95"]}]
            Path(m, "topo-data.json").write_text(json.dumps({"nodes": nodes, "edges": []}), encoding="utf-8")
            r = tool("symcheck.py", m, "--repo", repo)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("symbol/line agreement: 2 ok, 1 mismatched, 0 not checkable", r.stdout)
            self.assertIn("f:src/s3.go#S3 @ src/s3.go:90-95", r.stdout)


if __name__ == "__main__":
    unittest.main()
