package main

import (
	"encoding/json"
	"fmt"
	"github.com/google/cel-go/cel"
	apiservercel "k8s.io/apiserver/pkg/cel"
	openapicel "k8s.io/apiserver/pkg/cel/openapi"
	"k8s.io/kube-openapi/pkg/validation/spec"
	"os"
)

type Expr struct {
	Name       string `json:"name"`
	Expression string `json:"expression"`
}
type Policy struct {
	Spec struct {
		Variables   []Expr `json:"variables"`
		Validations []Expr `json:"validations"`
	} `json:"spec"`
}
type Check struct {
	Variables   []Expr
	Programs    []cel.Program
	VarPrograms []cel.Program
}

type TestCase struct {
	Name     string                 `json:"name"`
	Pass     bool                   `json:"pass"`
	NoErrors bool                   `json:"noErrors"`
	Input    map[string]interface{} `json:"input"`
}

func programs(env *cel.Env, policies []Policy) []Check {
	checks := []Check{}
	for _, p := range policies {
		c := Check{Variables: p.Spec.Variables}
		for _, v := range p.Spec.Variables {
			c.VarPrograms = append(c.VarPrograms, compile(env, v.Expression))
		}
		for _, v := range p.Spec.Validations {
			c.Programs = append(c.Programs, compile(env, v.Expression))
		}
		checks = append(checks, c)
	}
	return checks
}

func main() {
	raw, err := os.ReadFile("policies.json")
	must(err)
	var policies []Policy
	must(json.Unmarshal(raw, &policies))
	deployment := schema("deployment.schema.json")
	namespace := schema("namespace.schema.json")
	deploymentType := openapicel.SchemaDeclType(deployment, true).MaybeAssignTypeName("Deployment")
	namespaceType := openapicel.SchemaDeclType(namespace, true).MaybeAssignTypeName("Namespace")
	base, err := cel.NewEnv()
	must(err)
	opts, err := apiservercel.NewDeclTypeProvider(deploymentType, namespaceType).EnvOptions(base.TypeProvider())
	must(err)
	opts = append(opts, cel.Variable("object", deploymentType.CelType()), cel.Variable("oldObject", deploymentType.CelType()), cel.Variable("request", cel.DynType), cel.Variable("namespaceObject", namespaceType.CelType()), cel.Variable("variables", cel.DynType))
	env, err := base.Extend(opts...)
	must(err)
	_, bad := env.Compile("object.metadata.namespace == oldObject.metadata.namespace")
	if bad.Err() == nil {
		panic("Regression fixture failed to reproduce unescaped namespace")
	}
	fmt.Println("PASS typed-schema-reproduces-unescaped-namespace-error")
	runtimeEnv, err := cel.NewEnv(
		cel.Variable("object", cel.DynType), cel.Variable("oldObject", cel.DynType),
		cel.Variable("request", cel.DynType), cel.Variable("namespaceObject", cel.DynType),
		cel.Variable("variables", cel.DynType))
	must(err)
	// v1.30 admission's filter.go supplies raw unstructured maps at runtime.
	// A schema-adapter-only check hides the escaped-key incompatibility.
	rawFixture := map[string]interface{}{
		"object":    map[string]interface{}{"metadata": map[string]interface{}{"namespace": "k8sagentsystem"}},
		"oldObject": map[string]interface{}{"metadata": map[string]interface{}{"namespace": "k8sagentsystem"}},
	}
	_, _, err = compile(runtimeEnv, "object.metadata.__namespace__ == oldObject.metadata.__namespace__").Eval(rawFixture)
	if err == nil {
		panic("Regression fixture failed to reproduce escaped namespace runtime error")
	}
	fmt.Println("PASS raw-map-reproduces-escaped-namespace-runtime-error")
	var suite []TestCase
	raw, err = os.ReadFile("cases.json")
	must(err)
	must(json.Unmarshal(raw, &suite))
	failed := 0
	for _, mode := range []struct {
		name string
		env  *cel.Env
	}{{"schema-checked-raw-maps", env}, {"admission-raw-maps", runtimeEnv}} {
		checks := programs(mode.env, policies)
		for _, tc := range suite {
			// The variable bindings below mutate the input: isolate all cases/modes.
			inputJSON, err := json.Marshal(tc.Input)
			must(err)
			var input map[string]interface{}
			must(json.Unmarshal(inputJSON, &input))
			tc.Input = normalize(input).(map[string]interface{})
			pass := true
			evaluationErrors := 0
			for _, c := range checks {
				vars := map[string]interface{}{}
				tc.Input["variables"] = vars
				for i, pr := range c.VarPrograms {
					v, _, err := pr.Eval(tc.Input)
					if err != nil {
						evaluationErrors++
						pass = false
						break
					}
					vars[c.Variables[i].Name] = v
				}
				for _, pr := range c.Programs {
					v, _, err := pr.Eval(tc.Input)
					if err != nil {
						evaluationErrors++
					}
					if err != nil || v.Value() != true {
						pass = false
						break
					}
				}
			}
			if pass != tc.Pass || (tc.NoErrors && evaluationErrors != 0) {
				fmt.Printf("FAIL %s %s expected=%t got=%t evaluationErrors=%d\n", mode.name, tc.Name, tc.Pass, pass, evaluationErrors)
				failed++
			} else {
				fmt.Println("PASS", mode.name, tc.Name)
			}
		}
	}
	if failed > 0 {
		os.Exit(1)
	}
	fmt.Printf("CEL_KUBERNETES_1_30_SCHEMA_CASES_ALL_PASSED count=%d modes=2 evaluations=%d (local, not live admission)\n", len(suite), len(suite)*2)
}
func compile(env *cel.Env, s string) cel.Program {
	ast, issues := env.Compile(s)
	if issues.Err() != nil {
		panic(issues.Err())
	}
	p, e := env.Program(ast)
	must(e)
	return p
}
func must(e error) {
	if e != nil {
		panic(e)
	}
}
func schema(path string) *spec.Schema {
	raw, err := os.ReadFile(path)
	must(err)
	s := &spec.Schema{}
	must(json.Unmarshal(raw, s))
	return s
}

// Kubernetes schema declares replicas as integer; encoding/json defaults to double.
func normalize(v interface{}) interface{} {
	switch x := v.(type) {
	case float64:
		if x == float64(int64(x)) {
			return int64(x)
		}
		return x
	case map[string]interface{}:
		for k, v := range x {
			x[k] = normalize(v)
		}
		return x
	case []interface{}:
		for i, v := range x {
			x[i] = normalize(v)
		}
		return x
	default:
		return v
	}
}
