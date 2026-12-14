package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"time"
)

// engineTemplate is what Ollama says a model chats with.
type engineTemplate struct {
	Template string `json:"template"`
	Parser   string `json:"parser"`
}

func (a *agent) engineTemplateOf(ctx context.Context, engineModel string) (engineTemplate, error) {
	var t engineTemplate
	body, _ := json.Marshal(map[string]any{"model": engineModel})
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/api/show", bytes.NewReader(body))
	resp, err := engineClient(30 * time.Second).Do(req)
	if err != nil {
		return t, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return t, fmt.Errorf("the engine answered %d", resp.StatusCode)
	}
	err = json.NewDecoder(io.LimitReader(resp.Body, 4<<20)).Decode(&t)
	return t, err
}

// familyOfTemplate names the vetted family a placed model belongs to, from its record or, for a record written before
// 0.2.14 (no family in it), from the template an earlier agent gave it. It is "" when tpl is neither the family's
// current nor one of its earlier templates: then the template is not the agent's, and it is left alone. Earlier
// templates are matched first: the 0.2.10-0.2.13 "qwen3" template is today's "qwen3-plain".
func familyOfTemplate(recorded, tpl string) string {
	own := func(family string) bool {
		if t, ok := chatTemplates[family]; ok && t.template == tpl {
			return true
		}
		for _, o := range legacyTemplates[family] {
			if o == tpl {
				return true
			}
		}
		return false
	}
	if recorded != "" {
		if own(recorded) {
			return recorded
		}
		return ""
	}
	for family := range legacyTemplates {
		if own(family) {
			return family
		}
	}
	for family := range chatTemplates {
		if own(family) {
			return family
		}
	}
	return ""
}

// recreateWith creates engineModel again from itself with template t: Ollama reuses the weights it already holds, so
// nothing is downloaded or copied.
func (a *agent) recreateWith(ctx context.Context, engineModel string, t chatTemplate) error {
	create := map[string]any{"model": engineModel, "from": engineModel, "template": t.template,
		"parameters": map[string]any{"stop": t.stop}, "stream": false}
	if t.parser != "" {
		create["parser"] = t.parser
	}
	body, _ := json.Marshal(create)
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/api/create", bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	resp, err := engineClient(5 * time.Minute).Do(req)
	if err != nil {
		return err
	}
	msg, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("ollama create (%d): %s", resp.StatusCode, msg)
	}
	return nil
}

// upgradePlacedTemplates runs once when the agent starts, before it connects: a placed chat model still on a template
// an earlier agent gave it is created again with its family's current template and parser (0.2.14: Qwen3.5 gains tool
// calls). Only templates the agent itself put there are replaced. If the engine then would not use the new template,
// the previous one is put back and the model keeps serving as before.
func (a *agent) upgradePlacedTemplates(ctx context.Context) {
	if a.engineTag != "ollama" {
		return
	}
	a.mu.Lock()
	list := []placed{}
	for _, p := range a.placed {
		if p.Kind != "embed" && p.Engine == "ollama" {
			list = append(list, p)
		}
	}
	a.mu.Unlock()
	changed := false
	for _, p := range list {
		cur, err := a.engineTemplateOf(ctx, p.EngineModel)
		if err != nil {
			log.Printf("template check for placed %s: %v", p.Model, err)
			continue
		}
		family := familyOfTemplate(p.ChatTemplate, cur.Template)
		if family == "" {
			log.Printf("placed %s has a template this agent did not give it; left as it is", p.Model)
			continue
		}
		t := chatTemplates[family]
		if cur.Template != t.template || cur.Parser != t.parser {
			if err := a.recreateWith(ctx, p.EngineModel, t); err != nil {
				log.Printf("could not give placed %s the current %s template: %v", p.Model, family, err)
				continue
			}
			if err := a.templateProblem(ctx, p.EngineModel, t.parser); err != nil {
				log.Printf("placed %s keeps its previous template: %v", p.Model, err)
				_ = a.recreateWith(ctx, p.EngineModel, chatTemplate{template: cur.Template, stop: t.stop, parser: cur.Parser})
				continue
			}
			log.Printf("placed %s now has the current %s template (parser %q)", p.Model, family, t.parser)
		}
		if p.ChatTemplate != family || cur.Template != t.template || cur.Parser != t.parser {
			a.mu.Lock()
			if q, ok := a.placed[p.Model]; ok && q.Placement == p.Placement {
				q.ChatTemplate = family
				a.placed[p.Model] = q
			}
			a.mu.Unlock()
			changed = true
		}
	}
	if changed {
		a.mu.Lock()
		a.showCache = nil
		a.mu.Unlock()
		a.savePlacements()
	}
}
