using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Jellyfin.Plugin.Hana;

/// <summary>
/// Minimal typed client for the Hana REST API (v1).
/// </summary>
public static class ScraperClient
{
    /// <summary>
    /// A release as returned by <c>GET /v1/releases/{id}</c>.
    /// </summary>
    public sealed class Release
    {
        [JsonPropertyName("id")] public string Id { get; set; } = "";
        [JsonPropertyName("title_orig")] public string? TitleOrig { get; set; }
        [JsonPropertyName("title_lang")] public string? TitleLang { get; set; }
        [JsonPropertyName("title_en")] public string? TitleEn { get; set; }
        [JsonPropertyName("studio_orig")] public string? StudioOrig { get; set; }
        [JsonPropertyName("studio_label")] public string? StudioLabel { get; set; }
        [JsonPropertyName("release_date")] public string? ReleaseDate { get; set; }
        [JsonPropertyName("overview_orig")] public string? OverviewOrig { get; set; }
        [JsonPropertyName("overview_en")] public string? OverviewEn { get; set; }
        [JsonPropertyName("director")] public string? Director { get; set; }
        [JsonPropertyName("runtime")] public string? Runtime { get; set; }
        [JsonPropertyName("genres")] public List<Genre> Genres { get; set; } = new();
        [JsonPropertyName("people")] public List<Person> People { get; set; } = new();
        [JsonPropertyName("images")] public List<Image> Images { get; set; } = new();
    }

    /// <summary>
    /// A genre tag with its translation.
    /// </summary>
    public sealed class Genre
    {
        [JsonPropertyName("original")] public string? Original { get; set; }
        [JsonPropertyName("lang")] public string? Lang { get; set; }
        [JsonPropertyName("en")] public string? En { get; set; }
    }

    /// <summary>
    /// A person (actor / director) on a release.
    /// </summary>
    public sealed class Person
    {
        [JsonPropertyName("name")] public string? Name { get; set; }
        [JsonPropertyName("name_lang")] public string? NameLang { get; set; }
        [JsonPropertyName("role")] public string? Role { get; set; }
    }

    /// <summary>
    /// An image (poster / banner) for a release.
    /// </summary>
    public sealed class Image
    {
        [JsonPropertyName("kind")] public string? Kind { get; set; }
        [JsonPropertyName("path")] public string? Path { get; set; }
        [JsonPropertyName("url")] public string? Url { get; set; }
        [JsonPropertyName("width")] public int? Width { get; set; }
        [JsonPropertyName("height")] public int? Height { get; set; }
    }

    /// <summary>
    /// A search hit from <c>GET /v1/search</c>.
    /// </summary>
    public sealed class SearchHit
    {
        [JsonPropertyName("id")] public string Id { get; set; } = "";
        [JsonPropertyName("title_en")] public string? TitleEn { get; set; }
        [JsonPropertyName("title_orig")] public string? TitleOrig { get; set; }
        [JsonPropertyName("release_date")] public string? ReleaseDate { get; set; }
    }

    private static readonly System.Text.Json.JsonSerializerOptions _opts = new()
    {
        PropertyNameCaseInsensitive = true,
        ReadCommentHandling = System.Text.Json.JsonCommentHandling.Skip,
        AllowTrailingCommas = true
    };

    /// <summary>
    /// Fetch a release by canonical id. Returns null on 404/transport error.
    /// </summary>
    public static async Task<Release?> GetReleaseAsync(HttpClient http, string baseUrl, string id, CancellationToken cancellationToken)
    {
        try
        {
            using var resp = await http.GetAsync($"{baseUrl.TrimEnd('/')}/v1/releases/{Uri.EscapeDataString(id)}", cancellationToken).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode)
            {
                return null;
            }

            var json = await resp.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            return System.Text.Json.JsonSerializer.Deserialize<Release>(json, _opts);
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            return null;
        }
    }

    /// <summary>
    /// Search the scraper's stored library. Returns an empty list on error.
    /// </summary>
    public static async Task<List<SearchHit>> SearchAsync(HttpClient http, string baseUrl, string query, CancellationToken cancellationToken)
    {
        var list = new List<SearchHit>();
        try
        {
            var url = $"{baseUrl.TrimEnd('/')}/v1/search?q={Uri.EscapeDataString(query)}&limit=20";
            using var resp = await http.GetAsync(url, cancellationToken).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode)
            {
                return list;
            }

            var json = await resp.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            using var doc = System.Text.Json.JsonDocument.Parse(json);
            if (doc.RootElement.TryGetProperty("results", out var results) && results.ValueKind == System.Text.Json.JsonValueKind.Array)
            {
                foreach (var el in results.EnumerateArray())
                {
                    var hit = el.Deserialize<SearchHit>(_opts);
                    if (hit is not null)
                    {
                        list.Add(hit);
                    }
                }
            }
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            // fall through with an empty list
        }

        return list;
    }

    /// <summary>
    /// Ask the scraper to (re)scrape an id on demand. Returns true on 200.
    /// </summary>
    public static async Task<bool> ScrapeAsync(HttpClient http, string baseUrl, string id, CancellationToken cancellationToken)
    {
        try
        {
            var body = new { id };
            using var content = new StringContent(
                System.Text.Json.JsonSerializer.Serialize(body), Encoding.UTF8, "application/json");
            using var resp = await http.PostAsync($"{baseUrl.TrimEnd('/')}/v1/scrape", content, cancellationToken).ConfigureAwait(false);
            return resp.IsSuccessStatusCode;
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            return false;
        }
    }
}
