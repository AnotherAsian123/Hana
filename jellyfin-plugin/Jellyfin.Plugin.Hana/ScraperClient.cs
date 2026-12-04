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
    /// <summary>A release as returned by <c>GET /v1/releases/{id}</c>.</summary>
    public sealed class Release
    {
        /// <summary>Gets or sets the canonical id.</summary>
        [JsonPropertyName("id")] public string Id { get; set; } = string.Empty;

        /// <summary>Gets or sets the original title.</summary>
        [JsonPropertyName("title_orig")] public string? TitleOrig { get; set; }

        /// <summary>Gets or sets the English title.</summary>
        [JsonPropertyName("title_en")] public string? TitleEn { get; set; }

        /// <summary>Gets or sets the original studio name.</summary>
        [JsonPropertyName("studio_orig")] public string? StudioOrig { get; set; }

        /// <summary>Gets or sets the English studio name.</summary>
        [JsonPropertyName("studio_label")] public string? StudioLabel { get; set; }

        /// <summary>Gets or sets the label.</summary>
        [JsonPropertyName("label")] public string? Label { get; set; }

        /// <summary>Gets or sets the English label.</summary>
        [JsonPropertyName("label_en")] public string? LabelEn { get; set; }

        /// <summary>Gets or sets the series.</summary>
        [JsonPropertyName("series")] public string? Series { get; set; }

        /// <summary>Gets or sets the English series.</summary>
        [JsonPropertyName("series_en")] public string? SeriesEn { get; set; }

        /// <summary>Gets or sets the release date (YYYY-MM-DD).</summary>
        [JsonPropertyName("release_date")] public string? ReleaseDate { get; set; }

        /// <summary>Gets or sets the original overview.</summary>
        [JsonPropertyName("overview_orig")] public string? OverviewOrig { get; set; }

        /// <summary>Gets or sets the English overview.</summary>
        [JsonPropertyName("overview_en")] public string? OverviewEn { get; set; }

        /// <summary>Gets or sets the director.</summary>
        [JsonPropertyName("director")] public string? Director { get; set; }

        /// <summary>Gets or sets the runtime in minutes.</summary>
        [JsonPropertyName("runtime")] public string? Runtime { get; set; }

        /// <summary>Gets or sets a value indicating whether translation is still pending.</summary>
        [JsonPropertyName("pending")] public bool Pending { get; set; }

        /// <summary>Gets or sets the genres.</summary>
        [JsonPropertyName("genres")] public List<Genre> Genres { get; set; } = new();

        /// <summary>Gets or sets the people.</summary>
        [JsonPropertyName("people")] public List<Person> People { get; set; } = new();

        /// <summary>Gets or sets the images.</summary>
        [JsonPropertyName("images")] public List<Image> Images { get; set; } = new();

        /// <summary>Gets or sets the known variants.</summary>
        [JsonPropertyName("variants")] public List<Variant> Variants { get; set; } = new();
    }

    /// <summary>A genre tag with its translation.</summary>
    public sealed class Genre
    {
        /// <summary>Gets or sets the original term.</summary>
        [JsonPropertyName("original")] public string? Original { get; set; }

        /// <summary>Gets or sets the English term.</summary>
        [JsonPropertyName("en")] public string? En { get; set; }
    }

    /// <summary>A person (actor / director).</summary>
    public sealed class Person
    {
        /// <summary>Gets or sets the original name.</summary>
        [JsonPropertyName("name")] public string? Name { get; set; }

        /// <summary>Gets or sets the romanized name.</summary>
        [JsonPropertyName("name_en")] public string? NameEn { get; set; }

        /// <summary>Gets or sets the role (actor / director).</summary>
        [JsonPropertyName("role")] public string? Role { get; set; }

        /// <summary>Gets or sets Hana's person id (same across all stage names).</summary>
        [JsonPropertyName("person_id")] public string? PersonId { get; set; }

        /// <summary>Gets or sets the stage name used on this release when it differs from the main name.</summary>
        [JsonPropertyName("credited_as")] public string? CreditedAs { get; set; }

        /// <summary>Gets or sets the default photo URL.</summary>
        [JsonPropertyName("image_url")] public string? ImageUrl { get; set; }
    }

    /// <summary>An artwork option (<c>GET /v1/releases/{id}/candidates</c>).</summary>
    public sealed class Candidate
    {
        /// <summary>Gets or sets the candidate id.</summary>
        [JsonPropertyName("id")] public long Id { get; set; }

        /// <summary>Gets or sets the kind (poster / fanart / sample).</summary>
        [JsonPropertyName("kind")] public string? Kind { get; set; }

        /// <summary>Gets or sets the source provider.</summary>
        [JsonPropertyName("provider")] public string? Provider { get; set; }

        /// <summary>Gets or sets a value indicating whether this is a front-cover crop.</summary>
        [JsonPropertyName("cropped")] public bool Cropped { get; set; }

        /// <summary>Gets or sets the width.</summary>
        [JsonPropertyName("width")] public int? Width { get; set; }

        /// <summary>Gets or sets the height.</summary>
        [JsonPropertyName("height")] public int? Height { get; set; }

        /// <summary>Gets or sets the Hana URL serving this image.</summary>
        [JsonPropertyName("url")] public string? Url { get; set; }
    }

    /// <summary>Envelope of the candidates endpoint.</summary>
    public sealed class CandidatesResponse
    {
        /// <summary>Gets or sets the candidates.</summary>
        [JsonPropertyName("candidates")] public List<Candidate> Candidates { get; set; } = new();
    }

    /// <summary>A person record (<c>GET /v1/people/{id}</c>).</summary>
    public sealed class PersonRecord
    {
        /// <summary>Gets or sets the id.</summary>
        [JsonPropertyName("person_id")] public string PersonId { get; set; } = string.Empty;

        /// <summary>Gets or sets the main Japanese name.</summary>
        [JsonPropertyName("name_ja")] public string? NameJa { get; set; }

        /// <summary>Gets or sets the main romanized name.</summary>
        [JsonPropertyName("name_en")] public string? NameEn { get; set; }

        /// <summary>Gets or sets every other name the person is known by.</summary>
        [JsonPropertyName("also_known_as")] public List<string> AlsoKnownAs { get; set; } = new();

        /// <summary>Gets or sets the photo options.</summary>
        [JsonPropertyName("images")] public List<PersonImage> Images { get; set; } = new();
    }

    /// <summary>A person photo option.</summary>
    public sealed class PersonImage
    {
        /// <summary>Gets or sets the source (gfriends/..., theporndb, javbus).</summary>
        [JsonPropertyName("source")] public string? Source { get; set; }

        /// <summary>Gets or sets the Hana URL serving the photo.</summary>
        [JsonPropertyName("proxy_url")] public string? ProxyUrl { get; set; }

        /// <summary>Gets or sets the width, if known.</summary>
        [JsonPropertyName("width")] public int? Width { get; set; }

        /// <summary>Gets or sets the height, if known.</summary>
        [JsonPropertyName("height")] public int? Height { get; set; }
    }

    /// <summary>Envelope of <c>GET /v1/people</c>.</summary>
    public sealed class PeopleResponse
    {
        /// <summary>Gets or sets the matches.</summary>
        [JsonPropertyName("results")] public List<PersonRecord> Results { get; set; } = new();
    }

    /// <summary>An image (poster / fanart).</summary>
    public sealed class Image
    {
        /// <summary>Gets or sets the kind.</summary>
        [JsonPropertyName("kind")] public string? Kind { get; set; }

        /// <summary>Gets or sets the server-side path.</summary>
        [JsonPropertyName("path")] public string? Path { get; set; }

        /// <summary>Gets or sets the URL.</summary>
        [JsonPropertyName("url")] public string? Url { get; set; }

        /// <summary>Gets or sets the width.</summary>
        [JsonPropertyName("width")] public int? Width { get; set; }

        /// <summary>Gets or sets the height.</summary>
        [JsonPropertyName("height")] public int? Height { get; set; }
    }

    /// <summary>A variant (suffix) of a release.</summary>
    public sealed class Variant
    {
        /// <summary>Gets or sets the suffix.</summary>
        [JsonPropertyName("suffix")] public string? Suffix { get; set; }

        /// <summary>Gets or sets the label.</summary>
        [JsonPropertyName("label")] public string? Label { get; set; }
    }

    /// <summary>Result of <c>GET /v1/ids</c>.</summary>
    public sealed class IdInfo
    {
        /// <summary>Gets or sets the canonical id.</summary>
        [JsonPropertyName("canonical_id")] public string CanonicalId { get; set; } = string.Empty;

        /// <summary>Gets or sets the suffixes found in the text.</summary>
        [JsonPropertyName("suffixes")] public List<string> Suffixes { get; set; } = new();
    }

    /// <summary>Envelope of <c>GET /v1/search</c>.</summary>
    public sealed class SearchResponse
    {
        /// <summary>Gets or sets the hits.</summary>
        [JsonPropertyName("results")] public List<Release> Results { get; set; } = new();
    }

    private static readonly JsonSerializerOptions _opts = new()
    {
        PropertyNameCaseInsensitive = true,
        ReadCommentHandling = JsonCommentHandling.Skip,
        AllowTrailingCommas = true
    };

    private static string Root(string baseUrl) => baseUrl.TrimEnd('/');

    private static async Task<T?> GetJsonAsync<T>(HttpClient http, string url, CancellationToken cancellationToken)
        where T : class
    {
        try
        {
            using var resp = await http.GetAsync(url, cancellationToken).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode)
            {
                return null;
            }

            var stream = await resp.Content.ReadAsStreamAsync(cancellationToken).ConfigureAwait(false);
            return await JsonSerializer.DeserializeAsync<T>(stream, _opts, cancellationToken).ConfigureAwait(false);
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            return null;
        }
    }

    /// <summary>Resolve a file name / title to a canonical id via the server's parser.</summary>
    public static Task<IdInfo?> ResolveAsync(HttpClient http, string baseUrl, string text, CancellationToken cancellationToken) =>
        GetJsonAsync<IdInfo>(http, $"{Root(baseUrl)}/v1/ids?raw={Uri.EscapeDataString(text)}", cancellationToken);

    /// <summary>Fetch a release; with <paramref name="scrape"/> the server scrapes unknown ids first.</summary>
    public static Task<Release?> GetReleaseAsync(HttpClient http, string baseUrl, string id, bool scrape, CancellationToken cancellationToken) =>
        GetJsonAsync<Release>(http, $"{Root(baseUrl)}/v1/releases/{Uri.EscapeDataString(id)}{(scrape ? "?scrape=true" : string.Empty)}", cancellationToken);

    /// <summary>All artwork options for a release.</summary>
    public static async Task<List<Candidate>> GetCandidatesAsync(HttpClient http, string baseUrl, string id, CancellationToken cancellationToken)
    {
        var res = await GetJsonAsync<CandidatesResponse>(http, $"{Root(baseUrl)}/v1/releases/{Uri.EscapeDataString(id)}/candidates", cancellationToken).ConfigureAwait(false);
        return res?.Candidates ?? new List<Candidate>();
    }

    /// <summary>Get a person by Hana id.</summary>
    public static Task<PersonRecord?> GetPersonAsync(HttpClient http, string baseUrl, string personId, CancellationToken cancellationToken) =>
        GetJsonAsync<PersonRecord>(http, $"{Root(baseUrl)}/v1/people/{Uri.EscapeDataString(personId)}", cancellationToken);

    /// <summary>Find a person by any of their names (main name, alias or romanization).</summary>
    public static async Task<PersonRecord?> FindPersonAsync(HttpClient http, string baseUrl, string name, CancellationToken cancellationToken)
    {
        var res = await GetJsonAsync<PeopleResponse>(http, $"{Root(baseUrl)}/v1/people?name={Uri.EscapeDataString(name)}", cancellationToken).ConfigureAwait(false);
        return res?.Results.FirstOrDefault();
    }

    /// <summary>Search people.</summary>
    public static async Task<List<PersonRecord>> SearchPeopleAsync(HttpClient http, string baseUrl, string query, CancellationToken cancellationToken)
    {
        var res = await GetJsonAsync<PeopleResponse>(http, $"{Root(baseUrl)}/v1/people?q={Uri.EscapeDataString(query)}", cancellationToken).ConfigureAwait(false);
        return res?.Results ?? new List<PersonRecord>();
    }

    /// <summary>Search stored releases.</summary>
    public static async Task<List<Release>> SearchAsync(HttpClient http, string baseUrl, string query, CancellationToken cancellationToken)
    {
        var res = await GetJsonAsync<SearchResponse>(http, $"{Root(baseUrl)}/v1/search?q={Uri.EscapeDataString(query)}&limit=20", cancellationToken).ConfigureAwait(false);
        return res?.Results ?? new List<Release>();
    }

    /// <summary>Re-run every photo lookup for a person (StashDB, ThePornDB, gfriends, ...).</summary>
    public static async Task<bool> RefreshPersonAsync(HttpClient http, string baseUrl, string personId, CancellationToken cancellationToken)
    {
        try
        {
            using var content = new StringContent("{}", Encoding.UTF8, "application/json");
            using var resp = await http.PostAsync($"{Root(baseUrl)}/v1/people/{Uri.EscapeDataString(personId)}/refresh", content, cancellationToken).ConfigureAwait(false);
            return resp.IsSuccessStatusCode;
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            return false;
        }
    }

    /// <summary>Force a re-scrape of an id.</summary>
    public static async Task<bool> ScrapeAsync(HttpClient http, string baseUrl, string id, CancellationToken cancellationToken)
    {
        try
        {
            using var content = new StringContent(JsonSerializer.Serialize(new { id, force = true }), Encoding.UTF8, "application/json");
            using var resp = await http.PostAsync($"{Root(baseUrl)}/v1/scrape", content, cancellationToken).ConfigureAwait(false);
            return resp.IsSuccessStatusCode;
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            return false;
        }
    }
}
